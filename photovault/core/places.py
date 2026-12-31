"""Where a photo or video was taken, found without internet: the position in the file and a bundled city list.

Positions are read once per file into the table `geo`. Its key is marks.KEY (size and modified time), so they survive
moving, renaming and a rebuilt index. The files are only read."""
import functools
import gzip
import math
import os
import re
import struct
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

from . import db, marks

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data_geo")
BATCH = 400
WORKERS = 8
CITY_KM = 50  # a photo further than this from the next city only gets its region and country (islands, national parks)
MAX_KM = 120  # and further than this nothing at all
CELL = 0.5  # degrees per box of the city lookup
NAMES_VERSION = 1  # raise it when the city list or the way names are picked changes; update() then names all again
VIDEO = (".mp4", ".mov", ".m4v", ".3gp")
HEIF = (".heic", ".heif")
SCHEMA = "CREATE TABLE IF NOT EXISTS geo (key TEXT PRIMARY KEY, lat REAL, lon REAL, city TEXT, region TEXT, country TEXT)"
SHOWN = f"files.kind IN ('image','video') AND geo.lat IS NOT NULL AND NOT {marks.HIDDEN}"
JOIN = f"FROM files JOIN geo ON geo.key={marks.KEY} WHERE {SHOWN}"


def _noop(*a):
    pass


# ---------- positions in files ----------
def _ok(lat, lon):
    """The position, or None if it can't be one. Cameras without a fix write 0,0."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    if not (abs(lat) <= 90 and abs(lon) <= 180) or (abs(lat) < 1e-5 and abs(lon) < 1e-5):  # also false for NaN
        return None
    return round(lat, 6), round(lon, 6)


def _from_exif(exif):
    gps = exif.get_ifd(0x8825)

    def degrees(value, ref, minus):
        value = value if isinstance(value, (tuple, list)) else (value,)
        d = sum(float(v) / 60 ** n for n, v in enumerate(value[:3]))
        ref = ref.decode("ascii", "ignore") if isinstance(ref, bytes) else str(ref or "")
        return -d if ref.strip(" \0").upper().startswith(minus) else d
    if 2 not in gps or 4 not in gps:
        return None
    return _ok(degrees(gps[2], gps.get(1), "S"), degrees(gps[4], gps.get(3), "W"))


def _boxes(f, start, end):
    """(type, start, end) of the contents of each MP4/HEIF box. Stops at the first one that can't be right."""
    pos = start
    for _ in range(10000):
        if pos + 8 > end:
            return
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", f.read(8))[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            return
        yield kind, pos + head, pos + size
        pos += size


def _part(f, start, end, limit=1 << 20):
    f.seek(start)
    return f.read(max(0, min(end - start, limit)))


def _iso6709(text):
    """+38.7167-009.1333+012.3/ and the forms with minutes (+3843.00) and seconds (+384300.1)."""
    m = re.match(r"\s*([+-])(\d{1,6})(\.\d+)?([+-])(\d{1,7})(\.\d+)?", text)
    if not m:
        return None

    def degrees(sign, whole, part, width):
        part = float(part or 0)
        if len(whole) > width + 2:  # DDMMSS
            d = int(whole[:-4]) + int(whole[-4:-2]) / 60 + (int(whole[-2:]) + part) / 3600
        elif len(whole) > width:  # DDMM
            d = int(whole[:-2]) + (int(whole[-2:]) + part) / 60
        else:
            d = int(whole) + part
        return -d if sign == "-" else d
    return _ok(degrees(m[1], m[2], m[3], 2), degrees(m[4], m[5], m[6], 3))


def _apple_place(f, start, end):
    """iPhones keep the position in a list of named values: `keys` has the names, `ilst` the values by number."""
    if _part(f, start, start + 8)[4:8] != b"hdlr":
        start += 4  # some writers put a version number first
    parts = {kind: (a, b) for kind, a, b in _boxes(f, start, end)}
    if b"keys" not in parts or b"ilst" not in parts:
        return None
    raw, pos, number = _part(f, *parts[b"keys"]), 8, 0
    while pos + 8 <= len(raw):
        size = struct.unpack_from(">I", raw, pos)[0]
        if size < 8:
            return None
        number += 1
        if raw[pos + 8:pos + size] == b"com.apple.quicktime.location.ISO6709":
            break
        pos += size
    else:
        return None
    for kind, a, b in _boxes(f, *parts[b"ilst"]):
        if int.from_bytes(kind) == number:
            for kind2, c, d in _boxes(f, a, b):
                if kind2 == b"data":
                    return _iso6709(_part(f, c + 8, d, 200).decode("latin-1"))
    return None


def _from_video(f, size):
    for kind, a, b in _boxes(f, 0, size):
        if kind != b"moov":
            continue
        for kind2, c, d in _boxes(f, a, b):
            found = None
            if kind2 == b"udta":
                for kind3, e, g in _boxes(f, c, d):
                    if kind3 == b"\xa9xyz":  # text length, language, text
                        found = found or _iso6709(_part(f, e + 4, g, 200).decode("latin-1"))
            elif kind2 == b"meta":
                found = _apple_place(f, c, d)
            if found:
                return found
        return None
    return None


def _from_heif(f, size):
    """HEIC keeps EXIF as an item: `iinf` says which number it has, `iloc` where it is."""
    meta = next(((a, b) for kind, a, b in _boxes(f, 0, size) if kind == b"meta"), None)
    parts = {kind: (a, b) for kind, a, b in _boxes(f, meta[0] + 4, meta[1])} if meta else {}
    if b"iinf" not in parts or b"iloc" not in parts:
        return None
    a, b = parts[b"iinf"]
    item = None
    for kind, c, d in _boxes(f, a + (6 if _part(f, a, a + 1) == b"\0" else 8), b):
        raw = _part(f, c, d, 64)
        if kind == b"infe" and raw[0] in (2, 3):
            wide = 4 if raw[0] == 3 else 2
            if raw[6 + wide:10 + wide] == b"Exif":
                item = int.from_bytes(raw[4:4 + wide])
    if item is None:
        return None
    raw, pos = _part(f, *parts[b"iloc"]), 0

    def number(n):
        nonlocal pos
        if pos + n > len(raw):
            raise ValueError("cut off")
        pos += n
        return int.from_bytes(raw[pos - n:pos])
    version = number(4) >> 24
    sizes = number(2)
    offset_size, length_size, base_size, index_size = sizes >> 12, sizes >> 8 & 15, sizes >> 4 & 15, sizes & 15
    for _ in range(number(4 if version == 2 else 2)):
        this = number(4 if version == 2 else 2)
        method = number(2) & 15 if version else 0
        number(2)
        base, spots = number(base_size), []
        for _ in range(number(2)):
            number(index_size if version else 0)
            spots.append((base + number(offset_size), number(length_size)))
        if this == item:
            if method or not spots:
                return None
            data = _part(f, spots[0][0], spots[0][0] + spots[0][1])
            exif = Image.Exif()
            exif.load(b"Exif\0\0" + data[4 + int.from_bytes(data[:4]):])  # first 4 bytes: where the TIFF part starts
            return _from_exif(exif)
    return None


def _read(path):
    """Like read_gps, but raises OSError if the file can't be reached right now."""
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        try:
            if ext in VIDEO:
                return _from_video(f, os.fstat(f.fileno()).st_size)
            if ext in HEIF:
                return _from_heif(f, os.fstat(f.fileno()).st_size)
            with Image.open(f) as img:  # reads the header only
                if img.format == "PNG" and "exif" not in img.info:
                    return None  # Pillow would decode the whole picture to look for it at the end
                return _from_exif(img.getexif())
        except OSError as e:
            if e.errno:  # the disk, not the contents
                raise
        except Exception:  # a damaged file has no position; it must never stop the run
            pass
    return None


def read_gps(path) -> tuple | None:
    """(lat, lon) in degrees from a photo's EXIF or a phone video's header, or None."""
    try:
        return _read(str(path))
    except OSError:
        return None


# ---------- names ----------
def _reach(people: int) -> float:
    """Roughly how far a city extends from its centre, in km. Without it Times Square would be in New Jersey."""
    return min(10, 1.3 * math.sqrt(people / (math.pi * 4000)))


def _km(lat, lon, lat2, lon2):
    """Good enough for the short distances here."""
    east = (lon2 - lon + 180) % 360 - 180
    return math.hypot(lat2 - lat, east * math.cos(math.radians((lat + lat2) / 2))) * 111.2


class Cities:
    """Nearest city by a grid of boxes. Each city is (lat, lon, reach, name, region, country)."""

    def __init__(self, cities):
        self.boxes = {}
        for c in cities:
            self.boxes.setdefault((math.floor(c[0] / CELL), math.floor(c[1] / CELL)), []).append(c)

    def nearest(self, lat, lon, within=CITY_KM):
        up = within / 111.2
        side = min(180, up / max(0.01, math.cos(math.radians(min(89, abs(lat) + up)))))
        best, score, around = None, math.inf, round(360 / CELL)
        first, last = math.floor((lon - side) / CELL), math.floor((lon + side) / CELL)
        for y in range(math.floor((lat - up) / CELL), math.floor((lat + up) / CELL) + 1):
            for x in range(first, min(last, first + around - 1) + 1):
                for c in self.boxes.get((y, (x + around // 2) % around - around // 2), ()):
                    km = _km(lat, lon, c[0], c[1])
                    if km <= within and km - c[2] < score:
                        best, score = c, km - c[2]
        return best


@functools.lru_cache(1)
def _cities():
    with gzip.open(os.path.join(DATA, "cities.tsv.gz"), "rt", encoding="utf-8") as f:
        out, region, country = [], "", ""
        for line in f:
            p = line.rstrip("\n").split("\t")
            if len(p) == 2:  # heading: the following cities are in this region and country
                region, country = p
            else:
                out.append((int(p[1]) / 1000, int(p[2]) / 1000, _reach(int(p[3]) * 1000), p[0], region, country))
    return Cities(out)


def place_of(lat, lon) -> dict | None:
    """{"city", "region", "country"} of the city a position is in or near. The city is None if the next one is far away.
    None at all in the middle of the sea or the desert."""
    at = _ok(lat, lon)
    if not at:
        return None
    near = _cities().nearest(*at)
    c = near or _cities().nearest(*at, MAX_KM)
    return {"city": c[3] if near else None, "region": c[4], "country": c[5]} if c else None


def outline() -> bytes:
    """The map's coastlines, borders and labels as JSON, compressed with gzip (send it with Content-Encoding: gzip)."""
    with open(os.path.join(DATA, "outline.json.gz"), "rb") as f:
        return f.read()


def label(city, country) -> str:
    """Lisbon, Portugal. But only Monaco, not Monaco, Monaco."""
    return ", ".join(dict.fromkeys(x for x in (city, country) if x))


def fold(text) -> str:
    """For comparing names: no accents, no upper case, no apostrophes."""
    text = unicodedata.normalize("NFKD", str(text)).casefold().translate(str.maketrans("øłđıð", "oldid", "'’‘ʻʼ`"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


# ---------- the index ----------
def _named(key, at):
    p = (place_of(*at) if at else None) or {}
    return (key, *(at or (None, None)), p.get("city"), p.get("region"), p.get("country"))


def update(conn, progress=_noop, cancel=None) -> dict:
    """Read the positions of files that were not looked at yet. Can be stopped at any time and goes on from there.
    Files that can't be reached (disk not plugged in) are left for the next time."""
    t0 = time.time()
    conn.execute(SCHEMA)
    save = "INSERT OR REPLACE INTO geo(key, lat, lon, city, region, country) VALUES (?,?,?,?,?,?)"
    if db.get_meta(conn, "geo_names") != str(NAMES_VERSION):
        old = conn.execute("SELECT key, lat, lon FROM geo WHERE lat IS NOT NULL").fetchall()
        conn.executemany(save, [_named(r["key"], (r["lat"], r["lon"])) for r in old])
        db.set_meta(conn, "geo_names", NAMES_VERSION)
    conn.commit()
    todo = conn.execute(f"""SELECT {marks.KEY} AS key, MIN(path) AS path FROM files WHERE kind IN ('image','video')
                            AND {marks.KEY} NOT IN (SELECT key FROM geo) GROUP BY 1 ORDER BY 2""").fetchall()

    def look(r):
        try:
            return r["key"], _read(r["path"]), True
        except OSError:
            return r["key"], None, False
    done = found = missing = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for i in range(0, len(todo), BATCH):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            res = list(pool.map(look, todo[i:i + BATCH]))
            conn.executemany(save, [_named(key, at) for key, at, there in res if there])
            conn.commit()
            done += len(res)
            found += sum(at is not None for _, at, _ in res)
            missing += sum(not there for _, _, there in res)
            progress(done, len(todo), f"Looking for places {done:,}/{len(todo):,}")
    return {"looked_at": done - missing, "found": found, "unreachable": missing, "seconds": round(time.time() - t0, 1)}


def points(conn) -> list:
    """(file id, lat, lon, "Lisbon, Portugal" or "") of every photo and video with a position, newest first.
    Hidden ones are left out."""
    conn.execute(SCHEMA)
    return [(r["id"], r["lat"], r["lon"], label(r["town"], r["country"])) for r in conn.execute(
        f"SELECT files.id, geo.lat, geo.lon, COALESCE(geo.city, geo.region) AS town, geo.country {JOIN} "
        "ORDER BY files.date_taken DESC, files.id DESC")]


def place(conn, file_id) -> dict | None:
    """{"lat", "lon", "city", "region", "country"} of one file; names that aren't known are None."""
    conn.execute(SCHEMA)
    r = conn.execute(f"""SELECT geo.lat, geo.lon, geo.city, geo.region, geo.country FROM files
                         JOIN geo ON geo.key={marks.KEY} WHERE files.id=? AND geo.lat IS NOT NULL""", (int(file_id),)).fetchone()
    return dict(r) if r else None


def _groups(conn) -> dict:
    """Folded name -> [name to show, kind, file ids]. Where a name has several meanings the first one counts:
    country, then city, then region. So "Lisbon, Portugal" is the city and not the district around it."""
    conn.execute(SCHEMA)
    rows = conn.execute(f"SELECT files.id, geo.city, geo.region, geo.country {JOIN} AND geo.country IS NOT NULL "
                        "ORDER BY files.date_taken DESC, files.id DESC").fetchall()
    out = {}
    for kind in ("country", "city", "region"):
        for r in rows:
            name = r["country"] if kind == "country" else label(r[kind], r["country"])
            if r[kind]:
                g = out.setdefault(fold(name), [name, kind, []])
                if g[1] == kind:
                    g[2].append(r["id"])
    return out


def names(conn) -> list:
    """For the search box: {"name", "kind": country|city|region, "count"}, most photos first. ids_for takes each name."""
    return sorted(({"name": n, "kind": k, "count": len(ids)} for n, k, ids in _groups(conn).values()),
                  key=lambda x: (-x["count"], x["name"]))


def ids_for(conn, name) -> list:
    """File ids for a name from names(), or just "lisbon" (then all cities called that), newest first, without hidden
    ones. Upper case and accents don't matter."""
    want, groups = fold(name), _groups(conn)
    if want in groups:
        return groups[want][2]
    for kind in ("city", "region"):
        ids = [i for n, k, ids in groups.values() if k == kind and fold(n.split(", ")[0]) == want for i in ids]
        if ids:
            return ids
    return []
