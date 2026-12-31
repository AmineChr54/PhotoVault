"""Notes from the user about the app itself: text, pasted screenshots and a voice message.

They stay on this PC (APP_DIR/feedback, one folder per note) until they are dealt with, then the folder is removed."""
import json
import os
import re
import secrets
import time

from . import config

_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
_KINDS = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"\x1a\x45\xdf\xa3", ".webm"), (b"OggS", ".ogg"))
PICTURES, VOICE = (".png", ".jpg"), (".webm", ".ogg")


def folder() -> str:
    return os.path.join(config.APP_DIR, "feedback")


def _ext(data: bytes, allowed) -> str:
    """The type is read from the content, never from a name the page sends."""
    ext = next((e for magic, e in _KINDS if data.startswith(magic)), None)
    if ext not in allowed:
        raise ValueError("This kind of file can't be added")
    return ext


def save(text: str, page: str = "", version: str = "", pictures=(), voice: bytes | None = None,
         photo: dict | None = None) -> str:
    text = str(text or "").strip()
    if not text and not pictures and not voice:  # the photo alone says nothing about what is wrong
        raise ValueError("Write something, paste a screenshot or record a message first")
    files = [(f"screenshot-{i}{_ext(b, PICTURES)}", b) for i, b in enumerate(pictures, 1)]
    if voice:
        files.append((f"voice{_ext(voice, VOICE)}", voice))
    nid = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    d = os.path.join(folder(), nid)
    os.makedirs(d)
    for name, data in files:
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)
    # Written last: a note without it was cut off half way and is not listed.
    with open(os.path.join(d, "note.json"), "w", encoding="utf-8") as f:
        json.dump({"text": text, "page": str(page)[:200], "version": version, "ts": time.time(), "photo": photo,
                   "files": [n for n, _ in files]}, f, ensure_ascii=False, indent=1)
    return nid


def listing() -> list[dict]:
    """Open notes, oldest first."""
    out = []
    try:
        names = sorted(os.listdir(folder()))
    except FileNotFoundError:
        return out
    for n in names:
        try:
            with open(os.path.join(folder(), n, "note.json"), encoding="utf-8") as f:
                out.append({"id": n, **json.load(f)})
        except (OSError, ValueError):
            continue
    return out


def remove(nid: str) -> None:
    """Delete one note and only the files this module wrote into it."""
    if not _ID.fullmatch(str(nid)):
        raise ValueError("No such note")
    d = os.path.join(folder(), nid)
    if not os.path.isdir(d):
        raise LookupError("That note is not there any more")
    for n in os.listdir(d):
        if n == "note.json" or re.fullmatch(r"(screenshot-\d+|voice)\.(png|jpg|webm|ogg)", n):
            os.remove(os.path.join(d, n))
    os.rmdir(d)
