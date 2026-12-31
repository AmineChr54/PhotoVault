import math
import os
import struct
import threading

import pytest
from PIL import Image

from photovault.core import db, marks, places

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")  # Pillow about files that are broken on purpose


def box(kind, *content):
    data = b"".join(content)
    return struct.pack(">I4s", 8 + len(data), kind) + data


def gps_exif(lat, lon, refs=True):
    def dms(v):
        v = abs(v)
        return int(v), int(v * 60 % 60), round(v * 3600 % 60, 4)
    exif = Image.Exif()
    gps = exif.get_ifd(0x8825)
    gps[2], gps[4] = dms(lat), dms(lon)
    if refs:
        gps[1], gps[3] = "S" if lat < 0 else "N", "W" if lon < 0 else "E"
    return exif


def photo(path, at=None, exif=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", (32, 24), (90, 120, 40)).save(
        path, exif=(gps_exif(*at) if at else Image.Exif() if exif is None else exif).tobytes())
    return str(path)


def xyz(text):
    return box(b"moov", box(b"mvhd", bytes(100)), box(b"udta", box(b"\xa9xyz", struct.pack(">HH", len(text), 0x15C7), text)))


def movie(path, moov, before=box(b"ftyp", b"isom", bytes(4)) + box(b"mdat", bytes(5000))):
    path.write_bytes(before + moov)
    return str(path)


def near(got, want):
    return got is not None and math.dist(got, want) < 1e-4


PLACES = {"Lisbon": (38.7167, -9.1333), "Sydney": (-33.8688, 151.2093), "Rio de Janeiro": (-22.9068, -43.1729),
          "Tokyo": (35.6762, 139.6503)}


# ---------- reading ----------
@pytest.mark.parametrize("at", PLACES.values())
@pytest.mark.parametrize("ext", ["jpg", "webp", "tif", "png"])
def test_photo_gps_in_all_hemispheres(tmp_path, at, ext):
    assert near(places.read_gps(photo(tmp_path / f"a.{ext}", at)), at)


def test_photo_without_or_with_broken_gps(tmp_path):
    for n, at in enumerate([None, (0, 0), (91, 10), (10, 181)]):
        assert places.read_gps(photo(tmp_path / f"{n}.jpg", at)) is None
    nan = gps_exif(10, 10)
    nan.get_ifd(0x8825)[2] = (float("nan"),) * 3
    half = gps_exif(10, 10)
    del half.get_ifd(0x8825)[4]
    assert places._from_exif(nan) is None and places._from_exif(half) is None
    assert near(places.read_gps(photo(tmp_path / "noref.jpg", exif=gps_exif(10, 10, refs=False))), (10, 10))
    good = open(photo(tmp_path / "good.jpg", (10, 10)), "rb").read()
    for cut in range(0, 260, 7):
        (tmp_path / "cut.jpg").write_bytes(good[:cut])
        places.read_gps(tmp_path / "cut.jpg")  # must not raise
    assert places.read_gps(tmp_path / "missing.jpg") is None


@pytest.mark.parametrize("text,at", [
    (b"+38.7167-009.1333/", (38.7167, -9.1333)),
    (b"-33.8688+151.2093+012.345/", (-33.8688, 151.2093)),
    (b"-2254.408-04310.374/", (-22.9068, -43.1729)),
    (b"+354034.3+1393901.1/", (35.67619, 139.65031)),
    (b"+00.0000+000.0000/", None), (b"+95.0000+010.0000/", None), (b"nonsense", None), (b"", None),
])
def test_video_location(tmp_path, text, at):
    got = places.read_gps(movie(tmp_path / "v.mp4", xyz(text)))
    assert got is None if at is None else near(got, at)


def test_video_from_an_iphone(tmp_path):
    names = [b"com.apple.quicktime.make", b"com.apple.quicktime.location.ISO6709"]
    keys = box(b"keys", struct.pack(">II", 0, 2), *(box(b"mdta", n) for n in names))
    ilst = box(b"ilst", *(box(struct.pack(">I", n), box(b"data", struct.pack(">II", 1, 0), text))
                          for n, text in ((1, b"Apple"), (2, b"+38.7167-009.1333+010.000/"))))
    hdlr = box(b"hdlr", bytes(24))
    for full in (b"", bytes(4)):  # MOV, and MP4 where a version comes first
        assert near(places.read_gps(movie(tmp_path / "v.mov", box(b"moov", box(b"meta", full, hdlr, keys, ilst)))), PLACES["Lisbon"])


def test_broken_videos(tmp_path):
    good = xyz(b"+38.7167-009.1333/")
    big = struct.pack(">I4sQ", 1, b"mdat", 16 + 100) + bytes(100)  # 64-bit size
    assert near(places.read_gps(movie(tmp_path / "v.mp4", good, before=big)), PLACES["Lisbon"])
    for n in range(0, len(good), 3):
        places.read_gps(movie(tmp_path / "v.mp4", good[:n]))
        places.read_gps(movie(tmp_path / "v.mp4", good[:n] + b"\xff" * 8 + good[n + 8:]))
        places.read_gps(movie(tmp_path / "v.mp4", good[:n] + bytes(8) + good[n + 8:]))  # must neither raise nor hang


@pytest.mark.parametrize("version", [0, 1, 2])
def test_heic(tmp_path, version):
    tiff = gps_exif(*PLACES["Sydney"]).tobytes()  # starts with Exif\0\0
    exif = struct.pack(">I", 6) + tiff
    wide = ">I" if version == 2 else ">H"

    def file(offset):
        infe = b"".join(box(b"infe", bytes([2, 0, 0, 0]), struct.pack(">HH", n, 0), kind, b"\0") for n, kind in ((1, b"hvc1"), (2, b"Exif")))
        spot = lambda n, at, size: (struct.pack(wide, n) + (bytes(2) if version else b"") + bytes(2)
                                    + struct.pack(">HII", 1, at, size))
        iloc = bytes([version, 0, 0, 0, 0x44, 0]) + struct.pack(wide, 2) + spot(1, 0, 8) + spot(2, offset, len(exif))
        head = box(b"ftyp", b"heic", bytes(4)) + box(b"meta", bytes(4), box(b"hdlr", bytes(24)),
                                                      box(b"iinf", bytes(4), struct.pack(">H", 2), infe), box(b"iloc", iloc))
        return head + box(b"mdat", exif), len(head) + 8
    data = file(file(0)[1])[0]
    (tmp_path / "a.heic").write_bytes(data)
    assert near(places.read_gps(tmp_path / "a.heic"), PLACES["Sydney"])
    for n in range(0, len(data), 5):
        (tmp_path / "cut.heic").write_bytes(data[:n])
        places.read_gps(tmp_path / "cut.heic")


# ---------- names ----------
@pytest.mark.parametrize("lat,lon,city,country", [
    (38.7116, -9.1301, "Lisbon", "Portugal"),
    (35.6595, 139.7005, "Tokyo", "Japan"),
    (-33.8568, 151.2153, "Sydney", "Australia"),
    (48.8867, 2.3431, "Paris", "France"),  # Montmartre, not a district or suburb
    (50.941, 6.958, "Cologne", "Germany"),
    (36.7985, 10.171, "Tunis", "Tunisia"),
    (1.2834, 103.8607, "Singapore", "Singapore"),
])
def test_nearest_city(lat, lon, city, country):
    p = places.place_of(lat, lon)
    assert (p["city"], p["country"]) == (city, country)


def test_far_from_cities():
    assert places.place_of(30, -40) is None and places.place_of(-48, -123) is None and places.place_of(0, 0) is None
    assert places.place_of(90, 0) is None and places.place_of(float("nan"), 5) is None
    canyon = places.place_of(36.06, -112.14)
    assert canyon == {"city": None, "region": "Arizona", "country": "United States"}


def test_lookup_across_the_date_line():
    c = places.Cities([(-16.8, 179.98, 1, "East", "", "Fiji"), (-16.8, -179.5, 1, "West", "", "Fiji")])
    assert c.nearest(-16.8, -179.95)[3] == "East" and c.nearest(-16.8, 179.8)[3] == "East"


def test_same_answer_as_checking_every_city():
    every = [c for b in places._cities().boxes.values() for c in b]
    for lat, lon in ((52.1, 5.3), (-1.3, 36.9), (64.2, -21.5), (69.6, 18.9), (23.1, 113.4), (40.75, -74.0), (-54.8, -68.3)):
        km = [(places._km(lat, lon, c[0], c[1]), c) for c in every]
        best = min((d - c[2] for d, c in km if d <= places.CITY_KM), default=None)
        got = places._cities().nearest(lat, lon)
        assert places._km(lat, lon, got[0], got[1]) - got[2] == best


# ---------- index ----------
@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "lib.db")


def add(conn, path, kind="image", day="2024-05-01", mtime=None):
    st = os.stat(path)
    return conn.execute("""INSERT INTO files(path, root, rel, top, name, ext, kind, size, mtime, date_taken, date_src)
                           VALUES (?,'','','','','',?,?,?,?,'exif')""", (path, kind, st.st_size, mtime or st.st_mtime, day)).lastrowid


@pytest.fixture
def library(conn, tmp_path):
    ids = {}
    for n, (name, at) in enumerate([*PLACES.items(), ("Lisbon2", (38.70, -9.14)), ("Porto", (41.1496, -8.611)),
                                    ("ocean", (30, -40)), ("none", None)]):
        ids[name] = add(conn, photo(tmp_path / f"{name}.jpg", at), day=f"2024-05-{n + 1:02}", mtime=1.6e9 + n)
    ids["video"] = add(conn, movie(tmp_path / "v.mp4", xyz(b"+38.7167-009.1333/")), "video", "2020-01-01", 1.6e9 + 99)
    conn.commit()
    return ids


def test_update_points_and_names(conn, library):
    assert places.points(conn) == [] and places.names(conn) == [] and places.ids_for(conn, "Lisbon") == []
    seen = []
    res = places.update(conn, lambda *a: seen.append(a))
    assert (res["looked_at"], res["found"], res["unreachable"]) == (9, 8, 0) and seen[-1][:2] == (9, 9)
    pts = places.points(conn)
    assert len(pts) == 8 and pts[0][0] == library["ocean"] and pts[0][3] == ""  # newest first
    assert next(p for p in pts if p[0] == library["video"])[3] == "Lisbon, Portugal"
    lisbon = [library["Lisbon2"], library["Lisbon"], library["video"]]
    assert places.ids_for(conn, "lisbon") == places.ids_for(conn, "LISBON, Portugal") == lisbon
    assert places.ids_for(conn, "portugal") == [library["Porto"], *lisbon]
    assert places.ids_for(conn, "Atlantis") == places.ids_for(conn, "") == []
    listed = places.names(conn)
    assert listed[0] == {"name": "Portugal", "kind": "country", "count": 4}
    assert all(len(places.ids_for(conn, x["name"])) == x["count"] for x in listed)
    assert places.place(conn, library["Lisbon"])["city"] == "Lisbon" and places.place(conn, library["none"]) is None
    assert places.place(conn, library["ocean"])["country"] is None
    assert places.update(conn)["looked_at"] == 0


def test_hidden_photos_are_left_out(conn, library):
    places.update(conn)
    marks.mark(conn, [library["Lisbon"]], hidden=True)
    assert library["Lisbon"] not in [p[0] for p in places.points(conn)]
    assert library["Lisbon"] not in places.ids_for(conn, "Lisbon")
    assert {"name": "Lisbon, Portugal", "kind": "city", "count": 2} in places.names(conn)
    marks.mark(conn, [library["Lisbon"]], hidden=False)
    assert library["Lisbon"] in [p[0] for p in places.points(conn)]


def test_position_survives_a_move(conn, library, tmp_path):
    places.update(conn)
    conn.execute("UPDATE files SET path=? WHERE id=?", (str(tmp_path / "elsewhere.jpg"), library["Tokyo"]))
    assert places.update(conn)["looked_at"] == 0
    assert places.ids_for(conn, "Tokyo") == [library["Tokyo"]]


def test_resume_after_cancel(conn, library, monkeypatch):
    monkeypatch.setattr(places, "BATCH", 4)
    stop, opened, read = threading.Event(), [], places._read
    monkeypatch.setattr(places, "_read", lambda p: opened.append(p) or read(p))
    with pytest.raises(InterruptedError):
        places.update(conn, lambda *a: stop.set(), stop)
    assert len(opened) == 4 == conn.execute("SELECT COUNT(*) FROM geo").fetchone()[0]
    assert places.update(conn)["looked_at"] == 5
    assert len(opened) == len(set(opened)) == 9 and len(places.points(conn)) == 8


def test_unreachable_files_are_tried_again(conn, library, tmp_path):
    os.rename(tmp_path / "Tokyo.jpg", tmp_path / "away")
    assert places.update(conn)["unreachable"] == 1
    os.rename(tmp_path / "away", tmp_path / "Tokyo.jpg")
    assert places.update(conn)["found"] == 1 and places.ids_for(conn, "Tokyo") == [library["Tokyo"]]


def test_names_are_redone_for_a_new_city_list(conn, library):
    places.update(conn)
    conn.execute("UPDATE geo SET city='Old', country='Old'")
    db.set_meta(conn, "geo_names", 0)
    assert places.update(conn)["looked_at"] == 0
    assert len(places.ids_for(conn, "Lisbon")) == 3
