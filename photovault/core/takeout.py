"""Photos and videos from a Google Photos export (Google Takeout zips): originals to the external drives, lighter copies to the
library, in the same way and with the same code as from a phone (core/phone.py).

plan() says what is new, run() imports it, check() proves for every single file in the zips whether its exact content is on two
external disks. The zips are only ever read, and nothing here deletes them. Unknown always means no.

Each file is unpacked alone into the staging folder, so there is never a whole export on a disk. Its row in phone_files (phone =
'takeout') says `copying` until everything about it is done, so the next run goes on with it after a stop or a crash.

Names in a zip are not trusted: only the cleaned file name is used, the folder is the year the photo was taken."""
import collections
import contextlib
import functools
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import struct
import time
import unicodedata
import zipfile
import zoneinfo
from datetime import datetime, timedelta, timezone

from . import backup, config, dates, db, hashing, joblock, journal, lighten, marks, originals, phone, places
from .edits import _patient
from .lighten import RESERVE, _check, _full, _noop, _Skip, _Stop
from .originals import stat_of

PHONE, MODEL = "takeout", "Google Photos"  # in phone_files; MODEL is also the folder on the drives and in the Inbox
NEED = 2  # external disks that must have a file before check() calls it safe
HEAD = 256 << 10  # enough of a photo for its camera data
APART = 2 * 86400  # seconds between two dates from which on only one can be right
BATCH = 500  # photos that get their date or place in one commit
IN_MEMORY = 512 << 20  # larger files are never looked for inside another one
# Seconds between "taken" and the upload in which "taken" says nothing. Not more: a phone uploads many photos within a minute, and
# where the camera's own date is known, Google's was right for nearly all of those
UPLOAD = 5
OLDEST = 315_700_000  # January 1980: exFAT can't store an earlier file time
MOTION = re.compile(r"\.mp(~\d+)?", re.I)  # the video of a motion photo, which Google puts next to it a second time
SIDE = ".supplemental-metadata"
EDITED = ("-edited", "-effects", "-smile", "-mix", "-bearbeitet", "-modifié", "-modificato", "-bewerkt", "-edytowane", "-ha editado",
          "-editat", "-editado", "-編集済み")
ONE_DRIVE, ONLY_PC = "only one external drive has it", "only the library on this PC has it"
NOTES = "Google Photos notes"  # beginning of the name of the zip from save_notes()
NO_DRIVE = "Connect a drive for the originals first"
# Read members are remembered: a second look at 60 GB would take an hour. inside: this video is part of its motion photo
SCHEMA = """CREATE TABLE IF NOT EXISTS takeout (zip TEXT NOT NULL, at INTEGER NOT NULL, size INTEGER NOT NULL, hash TEXT,
            sha256 TEXT, inside INTEGER, PRIMARY KEY (zip, at))"""
# Favourites that were passed on once, by content. If the user takes one away later, that counts
FAVORITES = "CREATE TABLE IF NOT EXISTS takeout_favorites (size INTEGER NOT NULL, hash TEXT NOT NULL, PRIMARY KEY (size, hash))"
TOLD = """CREATE TABLE IF NOT EXISTS takeout_told (size INTEGER NOT NULL, hash TEXT NOT NULL, what TEXT NOT NULL,
          PRIMARY KEY (size, hash, what))"""  # the same for its date and its place
# What Google adds and nobody misses. Everything else that is no photo is named as unknown
EXTRAS = {"archive_browser.html", "print-subscriptions.json", "shared_album_comments.json", "user-generated-memory-titles.json"}
ALBUM = re.compile(r"metadata(\(\d+\))?\.json", re.I)


class _Damaged(Exception):
    """This member can't be read in full. The text says why."""


# ---------- what is in the zips ----------
def _empty(info) -> bool:
    """Certainly without any content. A size of 0 alone can be damage in the directory of the zip."""
    return not (info.file_size or info.CRC or info.compress_size > 2)


class _Zip:
    def __init__(self, path):
        self.path, self.name = os.path.abspath(path), os.path.basename(path)
        try:
            self.file = zipfile.ZipFile(self.path)
        except FileNotFoundError:
            raise RuntimeError(f"{self.name} is not there") from None
        except Exception:
            raise RuntimeError(f"{self.name} can't be read as a zip") from None
        h = hashing.xxhash.xxh3_128()
        for i in self.file.infolist():
            h.update(f"{i.filename}|{i.file_size}|{i.CRC}|{i.header_offset}\n".encode("utf-8", "surrogatepass"))
        self.id = h.hexdigest()  # the same for a copy of this zip on another drive

    def read(self, info, cancel=None):
        """The content in pieces. The checksum in the zip is compared at the end. Raises _Damaged."""
        n = 0
        if not info.file_size and not _empty(info):
            raise _Damaged("it is damaged in the zip")
        try:
            with self.file.open(info) as f:
                while data := f.read(hashing.CHUNK):
                    _check(cancel)
                    n += len(data)
                    yield data
        except InterruptedError:
            raise
        except Exception as e:  # each kind of compression has its own
            if isinstance(e, OSError):
                try:  # only this member, or everything?
                    with open(self.path, "rb") as f:
                        f.read(4)
                    self.file.fp.seek(0)
                    self.file.fp.read(4)
                except (OSError, ValueError):
                    raise _Stop("The drive with the export was disconnected") from None
            raise _Damaged("it is damaged in the zip") from None
        if n != info.file_size:
            raise _Damaged("it is damaged in the zip")


class _Note:
    """What a JSON file says about a photo."""

    def __init__(self, base, d):
        self.base, self.title = base, d["title"] if isinstance(d.get("title"), str) else ""
        self.trashed, self.taken, self.at = d.get("trashed") is True, None, None
        self.favorite, self.text, self.people = d.get("favorited") is True, bool(d.get("description")), bool(d.get("people"))
        self.kind, self.used, self.odd, self.upload = None, False, False, False
        self.created = self.time = None
        with contextlib.suppress(KeyError, TypeError, ValueError, OverflowError):
            self.created = int(d["creationTime"]["timestamp"])  # when it was uploaded
        try:
            self.taken = int(d["photoTakenTime"]["timestamp"]) or None  # 0: not known
        except (KeyError, TypeError, ValueError, OverflowError):
            self.odd = True
        if self.taken and not -2.2e9 < self.taken < time.time() + 2 * 86400:
            self.taken = None
        self.time = self.taken  # good enough for the time of the file
        if self.taken and self.created is not None and abs(self.taken - self.created) <= UPLOAD:
            self.taken, self.upload = None, True  # where Google knows nothing it writes the time of the upload
        for k in ("geoData", "geoDataExif"):  # the first may have been corrected by the user
            with contextlib.suppress(KeyError, TypeError):
                self.at = self.at or places._ok(d[k]["latitude"], d[k]["longitude"])

    def says(self):
        return self.taken, self.at, self.trashed


class _Member:
    def __init__(self, z, info, folder, name):
        self.zip, self.info, self.folder, self.name = z, info, folder, name
        self.size, self.at = info.file_size, info.header_offset
        m = re.search(r"\.[^.\s]+\Z", name)
        self.ext = m[0].lower() if m else ""
        self.kind = "motion" if MOTION.fullmatch(self.ext) else config.kind_of(self.ext)
        self.note = self.photo = None  # photo: the motion photo this video belongs to
        self.trashed = self.favorite = False

    def about(self, **more) -> dict:
        return {"zip": self.zip.name, "name": self.info.filename, "at": self.at, "size": self.size, **more}

    def clean(self) -> str:
        """A name that Windows can store, never a path."""
        ext = ".mp4" if self.kind == "motion" else self.ext
        stem = self.name if self.kind == "motion" else self.name[:len(self.name) - len(self.ext)]
        stem = "".join("_" if unicodedata.category(c)[0] == "C" else c for c in stem)[:100].strip()
        name = phone._local((stem or "_") + ext)
        return "_" + name if os.path.isreserved(name) else name


def _split(name) -> tuple:
    """("x.jpg", 1) for "x(1).jpg", otherwise (name, None)."""
    m = re.fullmatch(r"(.+)\((\d+)\)(\.[^.]*)?", name, re.S)
    return (m[1] + (m[3] or ""), int(m[2])) if m else (name, None)


def _unedited(name) -> str | None:
    """The name of the original of an edited photo."""
    name, n = _split(name)
    stem, ext = os.path.splitext(name)
    low = unicodedata.normalize("NFC", stem).lower()
    for e in EDITED:
        for cut in range(len(e), 1 if len(stem) >= 45 else len(e) - 1, -1):  # the end of long names is cut off
            if low.endswith(e[:cut]):
                return unicodedata.normalize("NFC", stem)[:-cut] + (f"({n})" if n else "") + ext
    return None


def _plain(text) -> str:
    return re.sub(r"[\W_]", "_", unicodedata.normalize("NFC", text)).lower()


class _Notes:
    """Finds the JSON of a file. Google cuts and numbers their names: "x.jpg.supplemental-metadata.json" can be
    "x.jpg.supplemental-me.json", "x.jpg.json" or "x.jp.json", and the one of "x(1).jpg" is "x.jpg.supplemental-metadata(1).json"."""

    def __init__(self):
        self.names, self.stems = {}, {}

    def add(self, folder, name, d) -> _Note:
        base, n = re.fullmatch(r"(.*?)(?:\((\d+)\))?\.json", name, re.I | re.S).groups()
        note, n = _Note(base, d), int(n) if n else None
        self.names.setdefault((folder, base.lower(), n), []).append(note)
        for cut in range(len(SIDE), -1, -1):
            if base.lower().endswith(SIDE[:cut]):
                stem, ext = os.path.splitext(base[:len(base) - cut])
                if config.kind_of(ext) in ("image", "video"):
                    note.kind = config.kind_of(ext)
                    self.stems.setdefault((folder, stem.lower(), n), []).append(note)
                    break
        return note

    def _whole(self, folder, name, n):
        full = (name + SIDE).lower()
        return [x for i in range(len(name), len(full) + 1) for x in self.names.get((folder, full[:i], n), ())]

    def _cut(self, folder, name, n):
        """Names so long that not even the extension is left. The title inside has to fit as well."""
        stem = _plain(os.path.splitext(name)[0])
        for i in range(len(name) - 1, 39, -1):
            found = [x for x in self.names.get((folder, name[:i].lower(), n), ()) if x.title and _plain(x.title).startswith(stem)]
            if found:
                return found
        return []

    def _stem(self, folder, name, n):
        """The video of a live photo, or an edited version of another kind."""
        return self.stems.get((folder, os.path.splitext(name)[0].lower(), n), [])

    def find(self, folder, name, own=False) -> _Note | None:
        """own: only the JSON of this very file, not the one of its photo or of its original."""
        was, video = None if own else _unedited(name), config.kind_of(os.path.splitext(name)[1]) == "video"
        for how in ((self._whole, self._cut),) if own else ((self._whole, self._cut), (self._stem,)):
            for x in (name, was) if was else (name,):
                forms = {(x, None), _split(x)}
                for look in how:
                    found = []
                    for form in forms:
                        fit = look(folder, *form)
                        if look == self._stem:  # IMG_1.jpg and IMG_1.png can be two different photos
                            fit = [f for f in fit if (video and f.kind == "image" if x == name else video or f.kind == "image")]
                        found += [f for f in fit if f.base.startswith(form[0])] or ([] if own else fit)  # IMG.jpg and IMG.JPG
                    if len({f.says() for f in found}) > 1:  # two that say different things: none is certain
                        return None
                    for f in found:
                        f.used = True
                    if found:
                        return next((f for f in found if f.favorite), found[0])
        return None


class _Export:
    """All members of all zips. The JSON of a photo can be in another zip than the photo."""

    def __init__(self, zips, progress, cancel):
        self.zips, self.media, self.other, self.notes = [], [], [], []
        self.extras, self.unread = [], []  # unread: (JSON file, why)
        self.sums = []  # [(name of a JSON file, its SHA-256)]
        found, jsons = _Notes(), []
        try:
            for path in zips:
                z = _Zip(path)
                if any(x.id == z.id for x in self.zips):  # a copy of one that is here already
                    z.file.close()
                    continue
                self.zips.append(z)
                for i in sorted(z.file.infolist(), key=lambda i: i.header_offset):
                    if i.is_dir() and not (i.file_size or i.compress_size or i.CRC):
                        continue
                    folder, _, name = i.filename.replace("\\", "/").rpartition("/")
                    m = _Member(z, i, folder, name)
                    if m.ext == ".json":
                        jsons.append(m)
                    else:
                        (self.media if m.kind in ("image", "video", "motion") else
                         self.extras if name.lower() in EXTRAS else self.other).append(m)
            for n, m in enumerate(jsons, 1):
                _check(cancel)
                if n % 200 == 0:
                    progress(n, len(jsons), f"Reading the export {n:,}/{len(jsons):,}")
                try:
                    if m.size > 1 << 20:
                        raise ValueError
                    data = b"".join(m.zip.read(m.info, cancel))
                    self.sums.append((m.info.filename, hashlib.sha256(data).hexdigest()))
                    d = json.loads(data)
                except (_Damaged, ValueError, RecursionError) as e:
                    self.unread.append((m, str(e) if isinstance(e, _Damaged) else "it can't be understood"))
                    continue
                if isinstance(d, dict) and "photoTakenTime" in d:
                    self.notes.append(found.add(m.folder, m.name, d))
                    if self.notes[-1].odd:
                        self.unread.append((m, "its date can't be understood"))
                elif m.name.lower() in EXTRAS or ALBUM.fullmatch(m.name) or isinstance(d, dict) and "title" in d and {"access", "date"} & set(d):
                    self.extras.append(m)
                else:
                    self.other.append(m)
        except BaseException:
            self.close()
            raise
        names = {(m.folder, m.name.lower()): m for m in self.media if m.kind == "image"}
        for m in self.media:
            m.note = found.find(m.folder, m.name)
            if m.kind == "motion":
                stem = MOTION.sub(".mp", m.name.lower()) if "~" in m.ext else m.name.lower()
                m.photo = next((p for s in (m.name.lower(), stem) for e in (".jpg", ".jpeg", ".heic")
                                if (p := names.get((m.folder, s + e)))), None)
        for m in self.media:
            m.note = m.note or m.photo and m.photo.note
            own = found.find(m.folder, m.name, True) or m.photo and found.find(m.folder, m.photo.name, True)
            m.trashed = own.trashed if own else m.folder.rpartition("/")[2].lower() == "trash"
            m.favorite = bool(m.note and m.note.favorite and not m.trashed and m.note.kind in (None, m.kind))  # not the video of a photo

    def warnings(self) -> list:
        """Signs that these are not all zips of the export. That the last one is missing can't be seen from the others."""
        part = re.compile(r"(.+-)(\d{3,})\.zip", re.I)
        out, parts, given = [], {}, {z.name.lower() for z in self.zips}
        for z in self.zips:
            if m := part.fullmatch(z.name):
                parts.setdefault(m[1].lower(), (m[1], set()))[1].add(int(m[2]))
        for folder in {os.path.dirname(z.path) for z in self.zips}:
            with contextlib.suppress(OSError):
                for n in sorted(os.listdir(folder)):
                    if (m := part.fullmatch(n)) and m[1].lower() in parts and n.lower() not in given:
                        out.append(f"{n} is in the same folder and was not looked at")
                        parts[m[1].lower()][1].add(int(m[2]))
        out += [f"{start}{n:03}.zip is missing" for start, have in parts.values() for n in range(1, max(have)) if n not in have]
        alone = sum(not n.used for n in self.notes)
        if alone:
            out.append(f"{alone:,} JSON files could not be matched to a photo in these zips")
        return list(dict.fromkeys(out))

    def close(self):
        for z in self.zips:
            z.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


# ---------- when and where ----------
@functools.cache
def _zones() -> dict:
    """{country: [(latitude, longitude, time zone)]} from the list that comes with the package tzdata. Empty without it."""
    out = {}
    with contextlib.suppress(ImportError, OSError):
        from importlib import resources
        top = resources.files("tzdata") / "zoneinfo"
        names = dict(x.split("\t")[:2] for x in (top / "iso3166.tab").read_text("utf-8").splitlines() if x[:1] not in ("#", ""))
        for x in (top / "zone.tab").read_text("utf-8").splitlines():
            if x[:1] not in ("#", ""):
                code, at, zone = x.split("\t")[:3]
                if at := places._iso6709(at):
                    out.setdefault(_country(names[code]), []).append((*at, zone))
    return out


def _country(name) -> str:
    name = places.fold(name).replace("&", "and").removeprefix("the ")
    name = re.sub(r"^st\b", "saint", name)
    return {"britain (uk)": "united kingdom", "korea (south)": "south korea", "korea (north)": "north korea", "czech republic": "czechia",
            "cote divoire": "ivory coast", "myanmar (burma)": "myanmar", "macau": "macao", "palestine": "palestinian territory",
            "samoa (american)": "american samoa", "samoa (western)": "samoa", "cape verde": "cabo verde",
            "eswatini (swaziland)": "eswatini", "congo (dem. rep.)": "democratic republic of the congo",
            "congo (rep.)": "republic of the congo"}.get(name, name)


def _local_time(taken, at) -> datetime:
    """Google's time is UTC. In the local time of the place if that is known, otherwise of this PC, as core/dates.py does.
    In a country with several time zones it is the one of the nearest large city, which can be an hour off near a border."""
    utc = datetime(1970, 1, 1) + timedelta(seconds=taken)
    place = at and places.place_of(*at)
    near = place and place["country"] and _zones().get(_country(place["country"]))
    if near:
        with contextlib.suppress(zoneinfo.ZoneInfoNotFoundError, ValueError, OverflowError):
            zone = zoneinfo.ZoneInfo(min(near, key=lambda z: places._km(*at, z[0], z[1]))[2])
            return utc.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)
    return dates._utc_to_local(utc)


def _stamp(m) -> int:
    """The time the file gets: when it was taken, as far as Google knows."""
    now = time.time()
    taken = m.note.time if m.note else None
    if taken is None:
        with contextlib.suppress(ValueError, OverflowError, OSError):
            taken = time.mktime((*m.info.date_time, 0, 0, -1))
    return int(min(now, max(OLDEST, now if taken is None else taken)))


def _from_google(m, at, named) -> datetime | None:
    """When Google says it was taken. named: the date in the file name, which knows better if the two are far apart."""
    d = _local_time(m.note.taken, at or m.note.at) if m.note and m.note.taken else None
    return None if d and named and abs(d - named) > timedelta(seconds=APART) else d


def _when(path, m) -> datetime | None:
    """The date the library will have for it: from the file, from Google or from the file name."""
    kind = config.kind_of(os.path.splitext(path)[1])
    with contextlib.suppress(OverflowError, ValueError, struct.error):  # a damaged video
        d, src = dates.best_date(path, kind, 0, dates.image_info(path)[0] if kind == "image" else None)
        if src in ("exif", "video"):
            return d
    named = dates.from_filename(m.clean())
    return _from_google(m, places.read_gps(path), named) or named


def _complete(conn, m, here, size, h) -> set:
    """Give the photo in the library the date and the place that only Google knows. here: the place in the file. The files stay
    as they are. Returns which of "date" and "place" it got."""
    told = set()
    path = phone._in_library(conn, size, h)
    r = path and m.note and conn.execute(f"SELECT id, date_taken, date_src, {marks.KEY} AS key FROM files WHERE path=?", (path,)).fetchone()
    if not r:
        return told
    d = _from_google(m, here, datetime.fromisoformat(r["date_taken"]) if r["date_src"] == "filename" else None)
    if d and r["date_src"] not in ("exif", "video", "manual"):
        with contextlib.suppress(ValueError):  # a date nobody could set by hand either
            marks.set_date(conn, [r["id"]], d.strftime("%Y-%m-%d %H:%M:%S"))
            told.add("date")
    if m.note.at and not here:
        if not conn.execute("SELECT 1 FROM geo WHERE key=? AND lat IS NOT NULL", (r["key"],)).fetchone():
            conn.execute("INSERT OR REPLACE INTO geo(key, lat, lon, city, region, country) VALUES (?,?,?,?,?,?)",
                         places._named(r["key"], m.note.at))
            told.add("place")
    _remember(conn, [(size, h, x) for x in told])
    return told


def _remember(conn, told) -> None:
    """Each thing is passed on once. What the user makes of it later counts."""
    conn.executemany("INSERT OR IGNORE INTO takeout_told(size, hash, what) VALUES (?,?,?)", told)


# ---------- new or known ----------
@contextlib.contextmanager
def _job(conn, cancel):
    """Everything here runs as the one long job. Whoever called this may hold the lock already."""
    with contextlib.nullcontext() if joblock.held() else joblock.hold(cancel=cancel):
        lighten._ready(conn)
        conn.execute(SCHEMA)
        conn.execute(FAVORITES)
        conn.execute(TOLD)
        conn.execute(places.SCHEMA)
        conn.commit()
        yield


def _turn(conn, cancel) -> bool:
    """Between two files: stop here, or let the user go first."""
    conn.commit()
    _check(cancel)
    return joblock.give_way(cancel)


def _seen(conn, m):
    return conn.execute("SELECT * FROM takeout WHERE zip=? AND at=? AND size=?", (m.zip.id, m.at, m.size)).fetchone()


def _learn(conn, m, sha, h, inside=None) -> None:
    conn.execute("INSERT OR REPLACE INTO takeout(zip, at, size, hash, sha256, inside) VALUES (?,?,?,?,?,?)",
                 (m.zip.id, m.at, m.size, h, sha, inside))
    conn.commit()


def _sums(m, cancel, tick=_noop, to=None) -> tuple:
    """(SHA-256, the hash used in the index) of a member, read completely. to: a file that gets its content."""
    a, b = hashlib.sha256(), hashing.xxhash.xxh3_128()
    for data in m.zip.read(m.info, cancel):
        a.update(data)
        b.update(data)
        if to:
            to.write(data)
        tick(len(data))
    return a.hexdigest(), b.hexdigest()


def _inside(m, cancel) -> tuple | None:
    """(size, SHA-256, hash) of the motion photo if this video is a part of it, byte for byte."""
    p = m.photo
    if not p or not m.size < p.size < IN_MEMORY:
        return None
    try:
        whole = b"".join(p.zip.read(p.info, cancel))
    except _Damaged:
        return None
    part = b"".join(m.zip.read(m.info, cancel))
    if not whole.endswith(part) and part not in whole:
        return None
    return p.size, hashlib.sha256(whole).hexdigest(), hashing.xxhash.xxh3_128_hexdigest(whole)


def _same_size(conn, size) -> bool:
    return conn.execute("""SELECT 1 FROM files WHERE size=?1 UNION ALL SELECT 1 FROM originals WHERE size=?1 UNION ALL
                           SELECT 1 FROM lightened WHERE orig_size=?1 UNION ALL
                           SELECT 1 FROM phone_files WHERE phone=?2 AND size=?1 LIMIT 1""", (size, PHONE)).fetchone() is not None


def _ours(conn, size, h):
    """The row of this content if it came from an export before."""
    return conn.execute("SELECT * FROM phone_files WHERE phone=? AND size=? AND hash=?", (PHONE, size, h)).fetchone()


def _not_there(conn, settings, size, h) -> list:
    """Folders where a copy does not count, as in phone._on_disks(): the backup archive gets emptied, and what the library does
    not have any more goes there with the next backup."""
    out = phone._own(settings)
    if settings.backup_target.strip():
        out.append(os.path.join(settings.backup_target, backup.ARCHIVE))
        if not phone._in_library(conn, size, h):
            out += [backup.dest_for(settings, s) for s in settings.backup_sources]
    return out


def _lacks(conn, settings, goal, size, h) -> bool:
    there = [r[0] for r in conn.execute("SELECT path FROM originals WHERE volume=? AND size=? AND hash=?", (goal["volume"], size, h))
             if (st := stat_of(r[0])) and st.st_size == size]
    return not there or all(originals.inside(p, _not_there(conn, settings, size, h)) for p in there)


def _hash_all(conn, size, cancel) -> None:
    """Library files of this size that were not read yet, also because they were moved by hand."""
    for r in conn.execute("SELECT id, path FROM files WHERE size=? AND hash IS NULL", (size,)).fetchall():
        try:
            if os.path.getsize(r["path"]) == size:
                conn.execute("UPDATE files SET hash=? WHERE id=?", (hashing.full_hash(r["path"], cancel), r["id"]))
                conn.commit()
        except InterruptedError:
            raise
        except OSError:
            pass


def _state(conn, settings, volumes, goals, size, h, cancel) -> str:
    """new, known, or bring: imported before, but a connected drive does not have the original (any more)."""
    _hash_all(conn, size, cancel)
    row = _ours(conn, size, h)
    if row and row["state"] != "done":
        return "new"  # cut off, whatever is already where
    if row:
        return "bring" if any(_lacks(conn, settings, g, size, h) for g in goals) else "known"
    return "known" if phone._where(conn, settings, volumes, size, h) else "new"


def _sort(conn, settings, ex, volumes, goals, read, also, progress, cancel) -> dict:
    """{"new", "bring", "known", "maybe", "inside", "trash", "empty", "again": [members], "damaged": [(member, why)], "twins": how
    many}. again: the twins, they still have to be compared.
    Reads only members whose size is here already. Without `read` not even those: they are "maybe"."""
    out = {k: [] for k in ("new", "bring", "known", "maybe", "inside", "trash", "empty", "again", "damaged")}
    out["twins"] = 0
    look, groups = [], {}
    for m in ex.media:
        row = _seen(conn, m)
        if _empty(m.info):
            out["empty"].append(m)
        elif m.trashed:
            out["trash"].append(m)
        elif m.kind == "motion" and (row["inside"] if row and row["inside"] is not None else m.photo and m.size < m.photo.size):
            out["inside"].append(m)  # only run() and check() look whether that is true
        else:
            look.append((m, row["hash"] if row else None))
    meter = phone._Meter(progress, sum(m.size for m, h in look if not h and _same_size(conn, m.size)) if read else 0)
    for m, h in look:
        _turn(conn, cancel)
        # Albums repeat the pictures of the years. Size and checksum are only good for counting; run() compares the contents
        first = groups.setdefault((m.size, m.info.CRC), m)
        if first is not m:
            out["twins"] += 1
            if not (first.note and first.note.taken) and m.note:
                first.note = m.note
            out["again"].append(m)
            continue
        if not h and _same_size(conn, m.size):
            if not read:
                out["maybe"].append(m)
                continue
            meter.show("Comparing with the library and the drives")
            try:
                sha, h = _sums(m, cancel, meter.add)
            except _Damaged as e:
                out["damaged"].append((m, str(e)))
                continue
            _learn(conn, m, sha, h, 0 if m.kind == "motion" and not m.photo else None)
        state = _state(conn, settings, volumes, goals, m.size, h, cancel) if h else "new"
        if state == "known" and (m.zip.name, m.at) in also and any(_lacks(conn, settings, g, m.size, h) for g in goals):
            state = "bring"
        out[state].append(m)
    return out


def _similar(conn, new, progress, cancel) -> int:
    """How many new photos have the capture second and the camera of one in the library: probably Google's smaller version."""
    n, photos = 0, [m for m in new if m.kind == "image"]
    for i, m in enumerate(photos, 1):
        _turn(conn, cancel)
        if i % 100 == 0:
            progress(i, len(photos), f"Looking for other versions {i:,}/{len(photos):,}")
        try:
            with m.zip.file.open(m.info) as f:
                head = f.read(HEAD)
        except Exception:
            continue
        when, camera, *_ = dates.image_info(io.BytesIO(head))
        n += bool(when and camera and conn.execute("SELECT 1 FROM files WHERE date_taken=? AND camera=? AND date_src='exif' LIMIT 1",
                                                   (when.strftime("%Y-%m-%d %H:%M:%S"), camera)).fetchone())
    return n


def _sum(members) -> dict:
    return {"files": len(members), "bytes": sum(m.size for m in members)}


def _uploads(ex) -> int:
    return sum(bool(m.note and m.note.upload) for m in ex.media if not m.trashed and m.kind != "motion")


def _lists(ex) -> dict:
    return {"other": [m.about() for m in ex.other if not _empty(m.info)], "extras": [m.about() for m in ex.extras],
            "empty": [m.about() for m in ex.media + ex.other if _empty(m.info)], "unread": [m.about(why=w) for m, w in ex.unread]}


def _short(conn, settings, todo, goals) -> str:
    """Why this does not fit, or nothing."""
    for g in goals:
        need = sum(m.size for m in todo["new"]) + sum(m.size for m in todo["bring"] if _lacks(conn, settings, g, m.size, _seen(conn, m)["hash"]))
        if need and g["free"] < need + RESERVE:
            return (f"There is not enough free space on the drive {g['name'] or g['path']}: {phone._gb(need + RESERVE)} needed, "
                    f"{phone._gb(g['free'])} free")
    return phone._pc_short(settings, [{"size": m.size} for m in todo["new"] + todo["bring"]], goals)


def _says(fn):
    """Without the special class of _Stop, which only this package knows."""
    @functools.wraps(fn)
    def inner(*args, **kw):
        try:
            return fn(*args, **kw)
        except _Stop as e:
            raise RuntimeError(str(e)) from None
    return inner


@_says
def plan(conn, settings, zips, progress=_noop, cancel=None, read=True) -> dict:
    """What an import would do. Changes nothing but the index. Scan the library and index the drives (lighten.index_originals)
    first, otherwise what is there counts as new. Reads the JSON files, and in full only members whose size is here already,
    each one once. read=False leaves that out, for a quick first answer: then they are "maybe".
        files, bytes     pictures and videos in the zips, without the trash. Videos of motion photos count separately
        new, known, bring, maybe, inside, trash, twins
                         {"files", "bytes"} each (twins: a number). bring: imported, but a drive has lost the original. inside: videos
                         that Google repeats next to their motion photo. twins: repeated in albums, counted once in the others
        similar          new photos with the capture second and camera of one in the library (None without read)
        no_notes         pictures and videos without a JSON file that certainly belongs to them
        favorites        pictures and videos that are favourites in Google, twins counted once
        dates, places    photos that are here already and get their date or place from Google, because the library has none. Not over a
                         date from the camera, the file name or the user. Without read only those that were compared before
        upload_dates     pictures and videos where Google's date is ignored, because it is only the time of the upload. Most of them have
                         their own
        descriptions, people   number of JSON files with a description or names of people. They are not imported
        damaged, other, extras, empty, unread
                         [{"zip", "name", "size", "at"}]. other: unknown, neither picture nor video. extras: files Google adds that
                         are no photos. unread: JSON files that can't be used. "why" in damaged and unread
        notes            number of JSON files about photos
        targets          as phone.targets(); short: why it does not fit, or "" (without read only what is certainly new)
        items            the new ones: [{"zip", "name", "size", "at", "kind"}]"""
    with _job(conn, cancel), _Export(zips, progress, cancel) as ex:
        volumes = phone._volumes(conn)
        goals = phone._goals(settings, volumes)
        s = _sort(conn, settings, ex, volumes, goals, read, (), progress, cancel)
        mine = [m for m in ex.media if not m.trashed and m.kind != "motion"]
        facts = collections.Counter(k[2] for k in _open_facts(conn, ex))
        return {**_sum(mine), **{k: _sum(s[k]) for k in ("new", "known", "bring", "maybe", "inside", "trash")}, "twins": s["twins"],
                "similar": _similar(conn, s["new"], progress, cancel) if read else None, "no_notes": sum(not m.note for m in mine),
                "damaged": [m.about(why=w) for m, w in s["damaged"]], **_lists(ex), "notes": len(ex.notes),
                "favorites": len({(m.size, m.info.CRC) for m in ex.media if m.favorite}),
                "upload_dates": _uploads(ex), "dates": facts["date"], "places": facts["place"],
                "descriptions": sum(n.text for n in ex.notes), "people": sum(n.people for n in ex.notes), "targets": phone.targets(settings, volumes),
                "short": _short(conn, settings, s, goals) if goals else NO_DRIVE, "items": [m.about(kind=m.kind) for m in s["new"]]}


# ---------- what Google knows about photos that are here ----------
def _apart(conn) -> set:
    """Keys of lighter copies whose original has marks of its own, because it was there as a second copy when it got them. What is
    marked on the lighter copy would overwrite those."""
    return {r[0] for r in conn.execute("""SELECT l.key FROM lightened l JOIN marks o ON o.key=l.was LEFT JOIN marks m ON m.key=l.key
        WHERE l.key<>l.was AND (o.favorite, o.hidden, o.date, o.caption) IS NOT (COALESCE(m.favorite, 0), COALESCE(m.hidden, 0), m.date, m.caption)""")}


def _here(conn, size, h, apart) -> list:
    """Numbers of all library files with this content, in full or as its lighter copy, without those in _apart()."""
    return [r["id"] for r in conn.execute(f"""SELECT id, path, size, mtime FROM files WHERE size=?1 AND hash=?2 UNION
                                              SELECT files.id, files.path, files.size, files.mtime FROM files
                                              JOIN lightened l ON l.key={marks.KEY} AND l.size=files.size
                                              WHERE l.orig_size=?1 AND l.orig_hash=?2""", (size, h)).fetchall()
            if (st := stat_of(r["path"])) and st.st_size == r["size"] and abs(st.st_mtime - r["mtime"]) < 1
            and originals.key_of(st) not in apart]


def _open_favorites(conn, ex) -> dict:
    """{(size, hash): numbers in the library} of Google's favourites that were not passed on yet."""
    done, out, apart = {tuple(r) for r in conn.execute("SELECT size, hash FROM takeout_favorites")}, {}, _apart(conn)
    for m in ex.media:
        row = m.favorite and _seen(conn, m)
        if row and row["hash"] and (m.size, row["hash"]) not in done and (ids := _here(conn, m.size, row["hash"], apart)):
            out[m.size, row["hash"]] = ids
    return out


def _pass_on(conn, todo) -> int:
    """Mark them, each one once in its life. Only ever adds. Returns how many photos are new favourites."""
    def mark(some) -> int:
        ids = [i for k in some for i in todo[k]]
        before = {r[0] for r in conn.execute(f"SELECT id FROM files WHERE {marks.KEY} IN (SELECT key FROM marks WHERE favorite=1)")}
        try:
            conn.executemany("INSERT OR IGNORE INTO takeout_favorites(size, hash) VALUES (?,?)", some)
            marks.mark(conn, ids, favorite=True)  # commits both
        except (ValueError, LookupError, OSError):  # one of them can't be told apart from another photo: all but that one
            conn.rollback()
            half = len(some) // 2
            return mark(some[:half]) + mark(some[half:]) if half else 0
        return sum(not before & set(todo[k]) for k in some)
    return mark(list(todo)) if todo else 0


def _open_facts(conn, ex) -> dict:
    """{(size, hash, "date" or "place"): {number in the library: what Google knows}}, where the library knows nothing itself: no date
    but the time of the file, and that is not much older than Google's; no place in the file or in the index. Never what was passed on
    once already."""
    done, out, apart = {tuple(r) for r in conn.execute("SELECT size, hash, what FROM takeout_told")}, {}, _apart(conn)
    for m in ex.media:
        row = not m.trashed and m.note and (m.note.taken or m.note.at) and _seen(conn, m)
        if not row or not row["hash"]:
            continue
        want = {k for k in ((m.size, row["hash"], "date"), (m.size, row["hash"], "place")) if k not in done and k not in out}
        for i in _here(conn, m.size, row["hash"], apart) if want else ():
            r = conn.execute(f"""SELECT path, files.mtime, date_src, geo.key AS looked, geo.lat, geo.lon, EXISTS(SELECT 1 FROM marks WHERE key={marks.KEY}
                                 AND date IS NOT NULL) OR EXISTS(SELECT 1 FROM rough_dates WHERE key={marks.KEY}) AS own
                                 FROM files LEFT JOIN geo ON geo.key={marks.KEY} WHERE files.id=?""", (i,)).fetchone()
            try:
                at = (r["lat"], r["lon"]) if r["lat"] is not None else None if r["looked"] else places._read(r["path"])
            except OSError:
                continue
            older = OLDEST < r["mtime"] < (m.note.taken or 0) - APART  # the file was there before Google says it was taken
            if m.note.taken and not older and not r["own"] and r["date_src"] in (None, "", "mtime") and (k := (m.size, row["hash"], "date")) in want:
                with contextlib.suppress(ValueError, OverflowError):
                    d = _local_time(m.note.taken, at or m.note.at).strftime("%Y-%m-%d %H:%M:%S")
                    marks._parse(d)
                    out.setdefault(k, {})[i] = d
            if m.note.at and not at and (k := (m.size, row["hash"], "place")) in want:
                out.setdefault(k, {})[i] = m.note.at
    return out


def _pass_facts(conn, todo) -> dict:
    """Write them into the library, and that it was done, in one commit for each batch. Returns {"dates", "places"}: photos."""
    out = {"dates": 0, "places": 0}

    was = {}  # a place also counts for the original of a lighter copy, in case it comes back; marks do that by themselves
    for r in conn.execute("SELECT key, was FROM lightened"):
        was.setdefault(r["key"], {r["key"]}).add(r["was"])

    def write(some) -> None:
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")  # nobody sets a date between looking and writing
        try:
            ids = [i for k in some for i in todo[k]]
            keys = dict(zip(ids, marks._keys(conn, ids)))
            new = {what: [(keys[i], x) for k in some if k[2] == what for i, x in todo[k].items()] for what in ("date", "place")}
            conn.executemany("INSERT INTO marks(key, date) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET date=excluded.date "
                             "WHERE date IS NULL", new["date"])
            conn.executemany("""INSERT INTO geo(key, lat, lon, city, region, country) VALUES (?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
                                lat=excluded.lat, lon=excluded.lon, city=excluded.city, region=excluded.region, country=excluded.country
                                WHERE lat IS NULL""", [places._named(k, at) for key, at in new["place"] for k in was.get(key, (key,))])
            marks.apply_dates(conn)
            _remember(conn, some)
            conn.commit()
        except (ValueError, LookupError, OSError):  # one of them can't be told apart from another photo: all but that one
            conn.rollback()
            if half := len(some) // 2:
                write(some[:half])
                write(some[half:])
            return
        except BaseException:
            conn.rollback()
            raise
        for k in some:
            out[k[2] + "s"] += 1
    for i in range(0, len(todo), BATCH):
        write(list(todo)[i:i + BATCH])
    return out


# ---------- the import ----------
def _row(conn, m, size, sha, h, tmp) -> dict:
    """What phone.py needs to know about a file. Not in the index yet."""
    when = _when(tmp, m)
    name, stamp = m.clean(), _stamp(m)
    stem, ext = os.path.splitext(name)
    for n in range(10000):
        path = f"{when.year if when else 'No date'}/{stem}{f'_{n}' if n else ''}{ext}"
        if not conn.execute("SELECT 1 FROM phone_files WHERE phone=? AND path=? AND size=? AND mtime=?",
                            (PHONE, path, size, stamp)).fetchone():
            return {"model": MODEL, "path": path, "size": size, "mtime": stamp, "sha256": sha, "hash": h}
    raise _Skip("too many files have this name")


def _to_drives(conn, settings, goals, row, tmp, cancel, tick) -> list:
    """The verified originals of one file. Raises if no drive took it, a lighter copy alone is never enough."""
    for g in goals:
        if g["problem"] not in (phone.GONE, phone.FULL):  # what was wrong with another file
            g["problem"] = ""
    skip = _not_there(conn, settings, row["size"], row["hash"])
    paths = [p for g in goals if (p := phone._to_drive(conn, settings, g, row, tmp, cancel, tick, skip))]
    if not paths:
        if all(g["problem"] in (phone.GONE, phone.FULL) for g in goals):
            raise _Stop("The drives for the originals are " + " or ".join(sorted({g["problem"] for g in goals})))
        raise _Skip("no drive took the original: " + "; ".join(g["problem"] for g in goals))
    return paths


def _import(conn, settings, volumes, goals, m, tmp, also, cancel, tick, out) -> None:
    if m.kind == "motion" and m.photo and not ((seen := _seen(conn, m)) and seen["inside"] == 0):
        if _inside(m, cancel):
            _learn(conn, m, None, None, 1)
            out["inside"] += 1
            return
        _learn(conn, m, None, None, 0)
    problem = phone._pc_short(settings, [{"size": m.size}], goals)
    if problem:
        raise _Stop(problem)
    with open(tmp, "wb") as f:
        sha, h = _sums(m, cancel, tick, f)
    phone._flush(tmp)
    if phone._read(tmp, cancel) != (sha, h):
        raise _Skip("it arrived damaged on this PC")
    _learn(conn, m, sha, h, 0 if m.kind == "motion" else None)
    state = _state(conn, settings, volumes, goals, m.size, h, cancel)
    if state == "known" and not ((m.zip.name, m.at) in also and any(_lacks(conn, settings, g, m.size, h) for g in goals)):
        out["known"] += 1  # its twin was first, for example
        return
    row = _ours(conn, m.size, h)
    if state != "new":  # only for the drives. In the library it may have been sorted, set aside or changed
        _to_drives(conn, settings, goals, row or _row(conn, m, m.size, sha, h, tmp), tmp, cancel, tick)
        out["brought"] += 1
        return
    if not row:
        new = _row(conn, m, m.size, sha, h, tmp)
        conn.execute("""INSERT INTO phone_files(phone, model, path, size, mtime, sha256, hash, state, first_seen, last_seen)
                        VALUES (?,?,?,?,?,?,?,'copying',?,?)""", (PHONE, *new.values(), time.time(), time.time()))
        conn.execute("INSERT OR REPLACE INTO checksums(hash, size, sha256) VALUES (?,?,?)", (h, m.size, sha))
        conn.commit()
        row = _ours(conn, m.size, h)
    os.utime(tmp, (row["mtime"], row["mtime"]))
    drives = _to_drives(conn, settings, goals, row, tmp, cancel, tick)
    here = places._read(tmp)  # now, because a file that stays in full is moved away from there
    after, why = phone._to_library(conn, settings, row, tmp, drives[0], cancel)
    told = _complete(conn, m, here, m.size, h)
    conn.execute("UPDATE phone_files SET state='done' WHERE id=?", (row["id"],))
    conn.commit()
    out["dates"] += "date" in told
    out["places"] += "place" in told
    out["copied"] += 1
    out["bytes"] += m.size
    out["after"] += after
    out["one_drive"] += len(drives) < NEED
    if why:
        out["full"][why] = out["full"].get(why, 0) + 1
    else:
        out["lighter"] += 1


def run(conn, settings, zips, progress=_noop, cancel=None, also=()) -> dict:
    """Import everything new, see plan(). Only starts if all of it fits, and with at least one drive. A drive that is away gets its
    originals when run() is called again with it. Can be stopped at any time, the next run goes on from there.
    also: entries of check()["missing"] that are in the library or on one drive already; they are copied to the drives as well.
        status    "ok", "cancelled" or "stopped: ..."
        copied, bytes      files that were imported, and their size in the zips
        lighter, after     how many are lighter copies in the library, and what all of them take up there
        full      {reason: files} that are in the library in full
        known     were here already; inside: videos that are a part of their motion photo, compared byte for byte
        brought   files that only went to a drive that did not have them
        one_drive imported files of which fewer than two drives have the original
        favorites photos that became favourites because they are in Google. New or known, but each one only once: if the user takes it
                  away, it stays away
        dates, places   photos that got their date or place from Google, new ones and those that were here. Each only once as well
        unread    JSON files that could not be used, see plan()
        skipped   [{"zip", "name", "size", "at", "why"}], damaged ones too. Tried again next time
        drives    [{"name", "path", "files", "bytes", "problem"}]; away: names of chosen drives that could not be used
        op        number in the history or None"""
    out = {"status": "ok", "copied": 0, "bytes": 0, "lighter": 0, "after": 0, "full": {}, "known": 0, "inside": 0, "brought": 0,
           "one_drive": 0, "favorites": 0, "dates": 0, "places": 0, "unread": [], "skipped": [], "drives": [], "away": [], "op": None}
    also = {(x["zip"], x["at"]) for x in also}
    with _job(conn, cancel):
        goals = []
        try:
            with _Export(zips, progress, cancel) as ex:
                _run(conn, settings, ex, goals, also, progress, cancel, out)
        except InterruptedError:
            out["status"] = "cancelled"
        except _Stop as e:
            out["status"] = f"stopped: {e}"
        mine = joblock.held()  # else stopped while another job has the lock: nothing is half done, and theirs is none of our business
        if mine:
            phone._stage(settings, clean=True)
        else:
            conn.execute("PRAGMA busy_timeout=1000")
        out["drives"] = [{k: g[k] for k in ("name", "path", "files", "bytes", "problem")} for g in goals]
        with contextlib.suppress(*(() if mine else (sqlite3.OperationalError,))):
            if out["copied"]:
                out["op"] = db.new_op(conn, "import", f"Import from Google Photos: {out['copied']:,} new, {out['lighter']:,} of them as "
                                                      "lighter copies", False)
            conn.commit()
    return out


def _run(conn, settings, ex, goals, also, progress, cancel, out) -> None:
    volumes = phone._volumes(conn)
    goals += phone._goals(settings, volumes)
    out["away"] = [t["name"] or t["folder"] for t in phone.targets(settings, volumes) if t["state"] != "ready"]
    if not goals:
        raise _Stop(NO_DRIVE)
    s = _sort(conn, settings, ex, volumes, goals, True, also, progress, cancel)
    out["known"], out["unread"] = len(s["known"]), _lists(ex)["unread"]
    out["skipped"] = [m.about(why=w) for m, w in s["damaged"]]
    short = _short(conn, settings, s, goals)
    if short:
        raise _Stop(short)
    todo = s["new"] + s["bring"]
    for m in s["again"]:  # read once to be sure that it really is the same as its twin
        row = _seen(conn, m)
        if row and row["hash"] and _state(conn, settings, volumes, goals, m.size, row["hash"], cancel) == "known":
            out["known"] += 1
        else:
            todo.append(m)
    for m in s["inside"]:
        if (seen := _seen(conn, m)) and seen["inside"]:
            out["inside"] += 1
        else:
            todo.append(m)
    phone._stage(settings, clean=True)  # left by a crash
    meter, step = phone._Meter(progress, sum(m.size for m in todo) * (1 + len(goals))), 0
    for i, m in enumerate(todo, 1):
        if _turn(conn, cancel):
            volumes = phone._volumes(conn)
        meter.show(f"Importing from Google Photos {i:,}/{len(todo):,}", step)
        tmp = os.path.join(phone._stage(settings), f"{i}_{os.getpid()}{os.path.splitext(m.clean())[1]}")
        try:
            _import(conn, settings, volumes, goals, m, tmp, also, cancel, meter.add, out)
        except InterruptedError:
            raise
        except (_Stop, sqlite3.Error):
            raise
        except Exception as e:  # one odd file must not stop the others
            conn.rollback()
            if _full(e):
                raise _Stop("The disk of this PC is full") from None
            out["skipped"].append(m.about(why=str(e) if isinstance(e, (_Skip, _Damaged, OSError)) else
                                          f"it could not be imported ({e.__class__.__name__})"))
        finally:
            conn.commit()
            base, ext = os.path.splitext(tmp)
            for p in (tmp, f"{base}.light{ext}"):
                with contextlib.suppress(OSError):
                    os.remove(p)
        step += m.size * (1 + len(goals))
    _turn(conn, cancel)
    out["favorites"] = _pass_on(conn, _open_favorites(conn, ex))
    for k, n in _pass_facts(conn, _open_facts(conn, ex)).items():
        out[k] += n
    meter.show(done=step)


# ---------- may the zips go? ----------
class _Proof:
    """Where one content was just read, each on another external disk."""

    def __init__(self):
        self.good, self.why, self.damaged = {}, "", []  # good: {disk: (path, size, modified time)}


def _prove(conn, settings, volumes, home, size, sha, h, cancel, tick) -> _Proof:
    _hash_all(conn, size, cancel)  # the backup of a photo only counts while the library has it
    out, unreadable = _Proof(), False
    found, away = phone._on_disks(conn, settings, {"size": size, "hash": h}, volumes, home)
    for disk, paths in found.items():
        for p in paths if len(out.good) < NEED else ():
            try:
                st = os.stat(p)
                if phone._read(p, cancel, tick)[0] == sha:
                    out.good[disk] = (p, st.st_size, st.st_mtime_ns)
                    break
                out.damaged.append(p)
                conn.execute("DELETE FROM originals WHERE path=?", (p,))  # so that run() puts a good one there
                conn.commit()
            except InterruptedError:
                raise
            except OSError:
                unreadable = True
    path = phone._in_library(conn, size, h)
    out.why = "the copy on a drive is damaged" if out.damaged else "the copy on a drive could not be read" if unreadable else \
        "a drive that should have it is not connected" if away else \
        ONE_DRIVE if out.good else \
        ONLY_PC if path and os.path.getsize(path) == size else "no drive has it"
    return out


def check(conn, settings, zips, progress=_noop, cancel=None) -> dict:
    """May the zips go? Reads every file in them completely, and its copies on two different external disks. The PC itself does not
    count: its copy may be replaced by a lighter one some day. Takes hours for a large export. Never deletes anything.
        status    "ok" or "cancelled" or "stopped: ..."
        safe      True only if it came to the end and everything was proved, its import is finished and every JSON file could be
                  read. Not for what Google had in its trash. It speaks only for `zips`, so show those and `warnings` with it
        zips      names of the zips it looked at; warnings: [text], e.g. when a part of the export is missing
        files, bytes   in the zips, without JSON files and trash
        proved    [{"zip", "name", "size", "at", "on": [two paths]}]. The video of a motion photo is proved by the photo if it is
                  a part of it, byte for byte; then it says "inside": True
        missing   [{"zip", "name", "size", "at", "why"}], everything else, also what is neither picture nor video. For run(also=...)
        trash     {"files", "missing": [...]}: left out by run() on purpose
        damaged   copies on the drives that are not what they were. The next run() puts good ones beside them
        unread, extras, empty, upload_dates   as in plan()
        notes     {"files", "descriptions", "people"}: JSON files about photos, and how many have a description or names of people.
                  The library only takes over date, place and favourite; save_notes() keeps all of it"""
    out = {"status": "ok", "safe": False, "zips": [], "warnings": [], "files": 0, "bytes": 0, "proved": [], "missing": [], "trash": {"files": 0, "missing": []},
           "damaged": [], "unread": [], "extras": [], "empty": [], "upload_dates": 0, "notes": {"files": 0, "descriptions": 0, "people": 0}}
    with _job(conn, cancel):
        try:
            with _Export(zips, progress, cancel) as ex:
                _prove_all(conn, settings, ex, progress, cancel, out)
        except InterruptedError:
            out["status"] = "cancelled"
        except _Stop as e:
            out["status"] = f"stopped: {e}"
    out["safe"] = out["status"] == "ok" and bool(out["files"]) and not out["missing"] and not out["unread"] and len(out["proved"]) == out["files"]
    return out


def _prove_all(conn, settings, ex, progress, cancel, out) -> None:
    volumes, home = phone._volumes(conn), phone._home_disks(settings)
    members = sorted([m for m in ex.media + ex.other if not _empty(m.info)], key=lambda m: (ex.zips.index(m.zip), m.at))
    out.update({k: v for k, v in _lists(ex).items() if k != "other"}, zips=[z.name for z in ex.zips], warnings=ex.warnings(), upload_dates=_uploads(ex),
               notes={"files": len(ex.notes), "descriptions": sum(n.text for n in ex.notes), "people": sum(n.people for n in ex.notes)})
    meter = phone._Meter(progress, sum(m.size for m in members) * (1 + NEED))
    proofs, results, step = {}, [], 0
    for i, m in enumerate(members, 1):
        if _turn(conn, cancel):
            volumes = phone._volumes(conn)
        meter.show(f"Checking the export {i:,}/{len(members):,}", step)
        step += m.size * (1 + NEED)
        proof, inside = None, False
        try:
            key = _inside(m, cancel) if m.kind == "motion" else None
            inside = bool(key)
            key = key or (m.size, *_sums(m, cancel, meter.add))
            if inside:
                _learn(conn, m, None, None, 1)
            else:
                _learn(conn, m, *key[1:], 0 if m.kind == "motion" else None)
            if key not in proofs:
                proofs[key] = _prove(conn, settings, volumes, home, *key, cancel, meter.add)
                out["damaged"] += proofs[key].damaged
            proof = proofs[key]
        except _Damaged as e:
            why = str(e)
        results.append((m, proof, inside, None if proof else why))
    if n := len(_open_favorites(conn, ex)):
        out["warnings"].append(f"{n:,} favourites from Google are not marked in the library yet. Import again first")
    facts = collections.Counter(k[2] for k in _open_facts(conn, ex))
    for what in ("date", "place"):
        if facts[what]:
            out["warnings"].append(f"{facts[what]:,} photos in the library have no {what}, but Google knows it. Import again first")
    told = {"descriptions": out["notes"]["descriptions"], "names of people": out["notes"]["people"]}
    if any(told.values()) and _notes_on(settings, ex, volumes, home, cancel) < NEED:
        out["warnings"].append(" and ".join(f"{n:,} {k}" for k, n in told.items() if n) + " are not saved on two drives yet. Save the notes first")
    # It took hours: is everything still there, unchanged and on the disk it was on?
    _turn(conn, cancel)
    home = phone._home_disks(settings)
    for (size, _, h), p in proofs.items():
        gone = _not_there(conn, settings, size, h) if p.good else []  # in the backup, and the library has lost it since
        for disk, (path, *was) in list(p.good.items()):
            st = stat_of(path)
            if not st or [st.st_size, st.st_mtime_ns] != was or phone._external(path, home) != disk or \
                    originals.inside(path, gone):
                del p.good[disk]
                p.why = "a copy on a drive went away while the others were checked"
    half = {tuple(r) for r in conn.execute("SELECT size, sha256, hash FROM phone_files WHERE phone=? AND state<>'done'", (PHONE,))}
    for key, p in proofs.items():
        if key in half:
            p.good, p.why = {}, "its import is not finished"
    for m, proof, inside, why in results:
        good = proof and len(proof.good) >= NEED
        if m.trashed:
            out["trash"]["files"] += 1
            if not good:
                out["trash"]["missing"].append(m.about(why=why or proof.why))
            continue
        out["files"] += 1
        out["bytes"] += m.size
        if good:
            out["proved"].append(m.about(on=[x[0] for x in proof.good.values()], **({"inside": True} if inside else {})))
        else:
            out["missing"].append(m.about(why=why or proof.why))
    lost = sum(x["why"] not in (ONE_DRIVE, ONLY_PC) for x in out["trash"]["missing"])
    if lost:
        out["warnings"].append(f"{lost:,} files from Google's trash may be only in these zips")
    meter.show(done=step)


# ---------- the notes ----------
def save_notes(settings, zips, folders, progress=_noop, cancel=None) -> dict:
    """Keep all JSON files of the zips: copies them, as they are, into one new zip in each of these folders on external drives. It is
    read back from the drive and every file in it compared. Nothing is ever overwritten. Returns
        files     how many JSON files there are; damaged: [{"zip", "name", "size", "at", "why"}], those can't be saved
        saved     [{"folder", "path", "bytes"}]; disks: on how many different physical disks
        failed    [{"folder", "why"}]
        ok        everything was saved in every folder, each on a disk of its own. check() finds these zips in the folders for the
                  originals and directly on a drive"""
    out = {"files": 0, "damaged": [], "saved": [], "disks": 0, "failed": [], "ok": False}
    with contextlib.nullcontext() if joblock.held() else joblock.hold(cancel=cancel):
        data, sums = _pack(zips, out, progress, cancel)
        for folder in folders:
            _check(cancel)
            progress(0, 0, "Saving the notes")
            try:
                out["saved"].append({"folder": str(folder), "path": _save(settings, os.path.abspath(folder), data, sums, cancel), "bytes": len(data)})
            except InterruptedError:
                raise
            except (_Skip, OSError) as e:
                out["failed"].append({"folder": str(folder), "why": "The drive is full" if _full(e) else str(e)})
    out["disks"] = len({originals.disk_of(x["path"]) for x in out["saved"]} - {None})
    out["ok"] = bool(out["files"] and out["saved"]) and not out["damaged"] and not out["failed"] and out["disks"] == len(out["saved"])
    return out


def _notes_on(settings, ex, volumes, home, cancel) -> int:
    """On how many external disks is a zip from save_notes() that has every JSON file of this export? Read just now."""
    disks, want = set(), set(ex.sums)
    for folder in dict.fromkeys([t["path"] for t in phone.targets(settings, volumes) if t["path"]] + [v for v in volumes.values() if v]):
        try:
            names = [n for n in os.listdir(folder) if n.startswith(NOTES) and n.lower().endswith(".zip")]
        except OSError:  # not there, or it went away
            continue
        for path in (os.path.join(folder, n) for n in names):
            disk = phone._external(path, home)
            if disk and disk not in disks and _has_notes(path, want, cancel):
                disks.add(disk)
    return len(disks)


def _has_notes(path, want, cancel) -> bool:
    try:
        if os.path.getsize(path) > IN_MEMORY:
            return False
        with open(path, "rb") as f:
            data = f.read()
        if phone._read(path, cancel)[0] != hashlib.sha256(data).hexdigest():  # past the cache: really from the drive
            return False
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            have = {(i.filename.partition("/")[2], hashlib.sha256(z.read(i)).hexdigest()) for i in z.infolist()}
    except InterruptedError:
        raise
    except Exception:  # damaged
        return False
    return want <= have


@_says
def _pack(zips, out, progress, cancel) -> tuple:
    """(the new zip, {name in it: (size, SHA-256)})"""
    buf, sums, seen = io.BytesIO(), {}, set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as new:
        for path in zips:
            z = _Zip(path)
            with z.file:
                if z.id in seen:
                    continue
                seen.add(z.id)
                infos = [i for i in z.file.infolist() if i.filename.lower().endswith(".json")]
                if sum(i.file_size for i in infos) > IN_MEMORY:
                    raise RuntimeError(f"The JSON files in {z.name} are too large")
                for n, i in enumerate(infos, 1):
                    if n % 200 == 0:
                        progress(n, len(infos), f"Reading the notes {n:,}/{len(infos):,}")
                    _check(cancel)
                    out["files"] += 1
                    try:
                        data = b"".join(z.read(i, cancel))
                    except _Damaged as e:
                        out["damaged"].append({"zip": z.name, "name": i.filename, "size": i.file_size, "at": i.header_offset, "why": str(e)})
                        continue
                    name = f"{os.path.splitext(z.name)[0]}/{i.filename}"  # two zips can have a file of the same name
                    while name in sums:
                        name = f"_{name}"
                    new.writestr(zipfile.ZipInfo(name, i.date_time if 1 <= i.date_time[1] <= 12 and 1 <= i.date_time[2] else (1980, 1, 1, 0, 0, 0)),
                                 data, zipfile.ZIP_DEFLATED)
                    sums[name] = len(data), hashlib.sha256(data).hexdigest()
    return buf.getvalue(), sums


def _save(settings, folder, data, sums, cancel) -> str:
    """Path of the new, verified zip in this folder."""
    if not os.path.isdir(folder):
        raise _Skip("This folder is not there")
    problem = phone.target_problem(settings, folder)
    if problem:
        raise _Skip(problem)
    if shutil.disk_usage(folder).free < len(data) + RESERVE:
        raise _Skip("The drive is full")
    dst = os.path.join(folder, f"{NOTES} {time.strftime('%Y-%m-%d')}.zip")
    tmp = f"{dst}.{os.getpid()}.pvtmp"
    try:
        with open(tmp, "xb") as f:
            f.write(data)
        phone._flush(tmp)
        if phone._read(tmp, cancel)[0] != hashlib.sha256(data).hexdigest():  # past the cache: really from the drive
            raise _Skip("what was written is not the same")
        with zipfile.ZipFile(tmp) as z:
            if {i.filename: (i.file_size, hashlib.sha256(z.read(i)).hexdigest()) for i in z.infolist()} != sums or len(z.infolist()) != len(sums):
                raise _Skip("what was written is not the same")
        while True:
            free = journal.unique_dest(dst)
            try:
                _patient(os.rename, tmp, free)  # refuses if there is a file by now
                return free
            except FileExistsError:
                continue
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)
