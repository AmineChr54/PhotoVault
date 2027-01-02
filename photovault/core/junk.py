"""Things the user may not want to keep: screenshots, blurry or blank photos, forwarded pictures and so on. Only
suggestions: files are read, never changed, and what was looked after (favourite, caption, own date) is never listed."""
import functools
import os
import re
import struct
import unicodedata

from . import marks
from .bestshot import _check, _noop, measure, remembered

KINDS = {  # in this order; a photo is listed under the first one that fits
    "screenshots": ("Screenshots", "The file name or the folder says it is a screenshot"),
    "documents": ("Documents and receipts", "The automatic tags say it shows a document or a receipt"),
    "forwarded": ("Pictures from chats", "The file name or the folder says it was received or sent in a chat app. "
                                         "Family photos can be among them"),
    "blank": ("Almost black or white", "There is practically nothing to see, the whole picture is black or white"),
    "blurry": ("Very blurry", "No part of the picture is sharp"),
    "short_videos": ("Very short videos", "Two seconds or shorter, maybe recorded by accident"),
}
PLAIN = 0.15        # bytes per pixel: blank and blurry photos compress well, so only files below this are opened
BLACK, WHITE = 30, 240  # 99.5% of the pixels are darker / brighter than this (0-255)
BLURRY = 0.05       # bestshot's "tile" value, sharpness of the sharpest part
MIN_PIXELS = 500_000  # smaller pictures are too coarse to call blurry
SHORT = 2.0         # seconds
SHORT_BYTES = 25 << 20  # two seconds of 4K are smaller
PHOTO_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".webp"}
BLANK_EXT = PHOTO_EXT | {".png", ".bmp", ".tif", ".tiff"}
MP4_EXT = {".mp4", ".mov", ".m4v", ".3gp"}
LOOKED_AFTER = (f"(files.date_src='manual' OR {marks.KEY} IN (SELECT key FROM marks WHERE favorite=1 OR hidden=1 "
                "OR date IS NOT NULL OR COALESCE(caption, '')<>''))")  # SQL condition on files
DOCUMENT_TAGS = {"document", "receipt"}

_SCREEN = re.compile(r"screen[ _-]?shot|bildschirmfoto|capture[ _]d.[eé]cran", re.I)
_SCREEN_DIRS = {"screenshot", "screenshots", "screenshots & recordings", "bildschirmfotos"}
_GAME_DIRS = re.compile(r"gaming|games|steam", re.I)
_PAPER_DIRS = re.compile(r"((desktop|phone) ?)?(wallpapers?|backgrounds?)|hintergrundbilder|fonds? d.[eé]cran", re.I)
_CHAT = re.compile(r"(img|vid|photo|stk)-\d{8}-wa\d{4}|whatsapp (image|video) \d|fb_img_\d|received_\d{6}", re.I)
_CHAT_DIRS = re.compile(r"sent|whatsapp|(whatsapp|telegram|viber)( business)? "
                        r"(images|video|documents|stickers|animated gifs)", re.I)


def _seconds(path, _boxes=()) -> dict:
    """Length of an MP4/MOV/3GP file from its header. Reads a few bytes only."""
    with open(path, "rb") as f:
        end, pos, inside = f.seek(0, 2), 0, False
        while pos + 8 <= end:
            f.seek(pos)
            size, kind = struct.unpack(">I4s", f.read(8))
            head = 8
            if size == 1:
                size, head = struct.unpack(">Q", f.read(8))[0], 16
            elif size == 0:
                size = end - pos
            if size < head:
                break
            if kind == b"moov" and not inside:
                pos, inside = pos + head, True
                continue
            if kind == b"mvhd" and inside:
                b = f.read(32)
                scale, length = struct.unpack(">IQ", b[20:32]) if b[0] == 1 else struct.unpack(">II", b[12:20])
                return {"seconds": length / scale if scale else 0}
            pos += size
    return {"seconds": 0}  # unknown


def _by_name(r, tags):
    """The kinds that need no look into the file."""
    dirs = [d.lower() for d in [os.path.basename(r["root"])] + r["rel"].split(os.sep)[:-1]]
    name = unicodedata.normalize("NFC", r["name"])
    chat = _CHAT.match(name) or any(_CHAT_DIRS.fullmatch(d) for d in dirs)
    if r["kind"] == "video":
        return "chat video" if chat else None
    if not r["camera"] and not any(_GAME_DIRS.match(d) for d in dirs) and \
            (_SCREEN.match(name) or any(d in _SCREEN_DIRS for d in dirs)):
        return "screenshots"
    if DOCUMENT_TAGS & {t.lower() for t in tags.get(r["path"], ())}:
        return "documents"
    if chat and not r["camera"]:  # chat apps remove the camera data, so with it this is an original
        return "forwarded"
    return None


_SHARED = re.compile(r"received_\d|fb_img_\d|messenger|\d{5,}(_\d{5,})+_[a-z](\W|$)|(img|photo)-\d{8}-wa\d{4}|whatsapp image \d", re.I)
_SHARED_DIRS = re.compile(r"messenger|facebook|whatsapp|instagram|telegram|viber", re.I)


def shared(rel) -> bool:
    """Sent by somebody or saved from a social network, by the name or the folder. Such pictures have lost their camera
    data and their date, so they can be from any time: also the old family photos that relatives send around."""
    folder, name = os.path.split(rel)
    return bool(_SHARED.match(name) or _SHARED_DIRS.search(folder))


OWN = 20  # so many pictures from one source are the user's own, and not single finds from the web
KNOWN = ("me", "known")  # somebody with a name is in it


@functools.lru_cache(1 << 17)  # asked for the whole library each time Life opens
def _place(root, rel) -> str:
    parts = rel.split(os.sep)
    if any(_PAPER_DIRS.fullmatch(d.strip()) for d in parts[:-1]):
        return "wallpapers"
    return _by_name({"root": root, "rel": rel, "path": "", "name": parts[-1], "kind": "image", "camera": None}, {}) or ""


def no_memories(conn, faces) -> tuple:
    """(ids of pictures that are clearly no memories, day of the first photo from one of the user's own cameras or None).
    Periods don't show these by themselves; nothing else happens to them. In doubt a picture is not in here.

    Screenshots and wallpapers always count. A picture saved from the web often has the date, and even the camera, of a
    stranger's photo. That can only be told for the time before the user had a camera: later it may be from a friend.
    faces: {path: "me", "known", "some" or "none"}. A path that is missing was not searched for faces yet."""
    rows = [r for r in conn.execute(f"""SELECT id, path, root, rel, camera, date_taken, date_src, {LOOKED_AFTER} AS kept FROM files
                                        WHERE kind='image' AND date_taken IS NOT NULL AND date_src<>'mtime'""")]
    shots = {}
    for r in rows:
        if r["camera"]:  # one photo of somebody the user knows is enough
            shots[r["camera"]] = shots.get(r["camera"], 0) + (OWN if faces.get(r["path"]) in KNOWN else 1)
    own = {c for c, n in shots.items() if n >= OWN}
    first = min((r["date_taken"][:10] for r in rows if r["camera"] in own and r["date_src"] == "exif"), default=None)
    early = {r["id"] for r in rows if first and r["date_taken"][:10] < first}
    # Old prints that were scanned and got their real date have no camera either, but then there are many, with people in them.
    scans = sum(r["id"] in early and not r["camera"] and r["date_src"] == "exif" and faces.get(r["path"]) != "none" for r in rows) >= OWN
    odd = set()
    for r in rows:
        if r["kept"]:  # it still counted above: a favourite must not change what the others are
            continue
        face, place = faces.get(r["path"]), _place(r["root"], r["rel"])
        sent = not r["camera"] and shared(r["rel"])
        if face in KNOWN or r["camera"] in own or sent and face != "none":
            continue
        found = r["id"] in early and not sent and r["date_src"] != "filename" and \
            (face == "none" and (r["camera"] or not scans) or not r["camera"] and r["date_src"] == "exif" and not scans)
        if place == "wallpapers" or place == "screenshots" and not r["camera"] or found:
            odd.add(r["id"])
    return odd, first


def _table(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS kept_suggestions (key TEXT PRIMARY KEY)")


def find(conn, tags=None, progress=_noop, cancel=None) -> list:
    """[{"kind", "title", "why", "ids"}], ids newest first, empty kinds left out.
    tags: {path: {"receipt", ...}} from the AI index."""
    _check(cancel)
    _table(conn)
    tags = tags or {}
    rows = conn.execute(f"""SELECT id, path, root, rel, name, ext, kind, size, camera, {marks.KEY} AS key,
                                   COALESCE(width * height, 0) AS pixels FROM files
                            WHERE kind IN ('image','video') AND size>0 AND NOT {LOOKED_AFTER}
                            AND {marks.KEY} NOT IN (SELECT key FROM kept_suggestions)
                            ORDER BY date_taken DESC, id DESC""").fetchall()
    # The moving part of a live photo lies next to the picture and has its name.
    stills = {os.path.splitext(r["path"])[0].lower() for r in conn.execute("SELECT path FROM files WHERE kind='image'")}
    kind, photos, videos = {}, [], []
    for r in rows:
        named = _by_name(r, tags)
        if named in KINDS:
            kind[r["id"]] = named
        elif r["kind"] == "image":
            if r["ext"] in BLANK_EXT and r["pixels"] and r["size"] / r["pixels"] < PLAIN:
                photos.append(r)
        elif not named and r["ext"] in MP4_EXT and r["size"] <= SHORT_BYTES and \
                os.path.splitext(r["path"])[0].lower() not in stills:
            videos.append(r)

    seen = remembered(conn, photos, measure, progress, cancel)
    for r in photos:
        m = seen.get(r["id"])
        if not m:
            continue
        if m["high"] <= BLACK or m["low"] >= WHITE:
            kind[r["id"]] = "blank"
        elif r["ext"] in PHOTO_EXT and r["pixels"] >= MIN_PIXELS and m["tile"] is not None and m["tile"] < BLURRY:
            kind[r["id"]] = "blurry"
    for i, m in remembered(conn, videos, _seconds, progress, cancel, text="Looking at videos").items():
        if 0 < m["seconds"] <= SHORT:
            kind[i] = "short_videos"

    _check(cancel)
    out = [{"kind": k, "title": title, "why": why, "ids": [r["id"] for r in rows if kind.get(r["id"]) == k]}
           for k, (title, why) in KINDS.items()]
    return [g for g in out if g["ids"]]


def keep(conn, ids) -> None:
    """Never suggest these again. Remembered like a mark, so it survives moving and renaming the file."""
    _table(conn)
    rows = [conn.execute(f"SELECT {marks.KEY} FROM files WHERE id=?", (int(i),)).fetchone() for i in ids]
    if None in rows:
        raise LookupError("A selected photo is not there any more")
    conn.executemany("INSERT OR IGNORE INTO kept_suggestions(key) VALUES (?)", [tuple(r) for r in rows])
    conn.commit()


def unkeep(conn, ids) -> None:
    """Undo keep(): they may be suggested again."""
    _table(conn)
    for i in ids:
        conn.execute(f"DELETE FROM kept_suggestions WHERE key=(SELECT {marks.KEY} FROM files WHERE id=?)", (int(i),))
    conn.commit()
