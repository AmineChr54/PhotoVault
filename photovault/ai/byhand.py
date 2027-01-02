"""Faces marked by hand: the user draws a square around a face that was not found, and says who it is.

It is a row in `face` like all others, so names, search, moving files and lighter copies work by themselves. face.marked is 0 for
a face that was found, 1 for one marked by hand in which the models then found the face too, and 2 for one they can make nothing
of (too small, too blurred), or not yet: its vector is empty, and people._load_faces() never gives it to anything that compares
faces. It has its name only because the user said so.

A mark nobody has named is stored as rejected, so nothing shows it. Naming it makes it visible, undo hides it again. Such rows stay:
the picture of a face is kept by the browser under its number, so a number must not be given out twice."""
import base64
import json
import math
import os
import subprocess
import threading

from . import paths, people, store

CROP = 144
NO_VECTOR = bytes(4 * 512)
SPACE = .7  # around the square, as part of its side: the detector wants to see more than the face
LOOK = 640  # the cut out part is made this large
SAME = .4  # a face that was found already covers so much of the square that it is the same one
_one = threading.Lock()  # one look at a time, each loads the models


def picture(path):
    """The whole picture, upright: the same way round as in the viewer and in the indexer."""
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        return ImageOps.exif_transpose(im).convert("RGB")


def save_face_crop(img, box, face_id):
    from PIL import Image
    paths.FACE_CROPS.mkdir(parents=True, exist_ok=True)
    x1, y1, x2, y2 = (float(v) for v in box)
    m = 0.25 * max(x2 - x1, y2 - y1)
    c = img.crop((max(0, x1 - m), max(0, y1 - m), min(img.width, x2 + m), min(img.height, y2 + m)))
    c.thumbnail((CROP, CROP), Image.Resampling.LANCZOS)
    c.save(paths.FACE_CROPS / f"{face_id}.jpg", "JPEG", quality=88)


def _overlap(a, b) -> float:
    both = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return both / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both + 1e-12)


# ---------- SQL only, in the window ----------
def add(conn, path, size, mtime, at) -> dict:
    """A new mark in this photo, not visible until people.this_is() names it. at: x1, y1, x2, y2 as parts of the upright picture.
    If there is a face already, it is that one. Returns it like people.faces_in(), and "new" if it still has to be named."""
    if not isinstance(at, list) or len(at) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in at):
        raise ValueError("Draw a square around the face first")
    at = [min(1., max(0., float(v))) for v in at]
    seen = conn.execute("SELECT size, mtime, hash FROM seen WHERE path=?", (path,)).fetchone()
    if not seen or not seen["hash"]:
        raise ValueError("This photo was not searched for faces yet. Mark the face after that")
    if seen["size"] != size or abs((seen["mtime"] or 0) - mtime) >= 1:  # the marks would belong to the picture it was before
        raise ValueError("This photo was changed and has to be searched for faces again first")
    img = picture(path)
    box = [at[0] * img.width, at[1] * img.height, at[2] * img.width, at[3] * img.height]
    if min(box[2] - box[0], box[3] - box[1]) < 4:
        raise ValueError("The square is too small")
    there = {r["id"]: _overlap(at, tuple(r)[1:]) for r in conn.execute("SELECT id, x1, y1, x2, y2 FROM face WHERE hash=? AND rejected=0 AND x1 IS NOT NULL", (seen["hash"],))}
    best = max(there, key=there.get, default=None)
    if best is not None and there[best] >= SAME:
        return next(f for f in people.faces_in(conn, path) if f["id"] == best)
    with conn:
        i = conn.execute("INSERT INTO face(hash, x1, y1, x2, y2, score, emb, rejected, marked) VALUES (?,?,?,?,?,0,?,1,2)", (seen["hash"], *at, NO_VECTOR)).lastrowid
        save_face_crop(img, box, i)
    return {"id": i, "person": None, "name": None, "hidden": False, "kind": "", "group": None, "marked": True, "new": True}


@people._whole
def remove(conn, face_id: int) -> None:
    """Take a mark away again. Nothing was found there, so nothing else knows about it."""
    people._write(conn)
    r = conn.execute("SELECT person_id FROM face WHERE id=? AND marked>0 AND rejected=0", (face_id,)).fetchone()
    if not r:
        raise ValueError("The faces have changed. Open the photo again")
    conn.execute("UPDATE face SET rejected=1, person_id=NULL, manual=0, cluster=-1 WHERE id=?", (face_id,))
    if r["person_id"] is not None:
        people.leave_if_empty(conn, r["person_id"])


def look_later(face_id: int, path, at) -> threading.Thread | None:
    """Let the models look at the mark, in a process of its own that ends afterwards. The user is typing the name meanwhile and never
    waits for this. If it fails, the next AI run tries again, see fill()."""
    if not paths.VENV_PY.exists() or paths.SETUP_MARKER.exists():
        return None

    def run():
        env = {**os.environ, "PYTHONPATH": str(paths.PROJECT), "PHOTOVAULT_AI_DATA": str(paths.DATA), "PYTHONIOENCODING": "utf-8"}
        try:
            with _one:
                r = subprocess.run([str(paths.VENV_PY), "-m", "photovault.ai.worker", "face", str(path), *(repr(float(v)) for v in at)], cwd=str(paths.PROJECT), env=env,
                                   capture_output=True, text=True, encoding="utf-8", timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            found = json.loads(r.stdout.splitlines()[-1])
            conn = store.connect()
            try:
                keep(conn, face_id, base64.b64decode(found["vec"]) if found["vec"] else None, found["side"])
            finally:
                conn.close()
        except Exception:
            pass
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def keep(conn, face_id: int, vec, side) -> None:
    """What look() said. side is not NULL from now on, so nobody looks again."""
    with conn:
        conn.execute("UPDATE face SET emb=COALESCE(?1, emb), side=?2, marked=CASE WHEN ?1 IS NULL THEN 2 ELSE 1 END WHERE id=?3 AND marked=2", (vec, side, face_id))


# ---------- with the models, in the worker ----------
def look(faces, img, at) -> tuple:
    """(vector as bytes or None, number as in sides.py). Only what would have counted as a face elsewhere gives a vector, and
    only if it is the one face in the square: another person's face must never get this name."""
    import numpy as np
    from PIL import Image

    from . import sides
    from .indexer import MIN_FACE
    x1, y1, x2, y2 = at[0] * img.width, at[1] * img.height, at[2] * img.width, at[3] * img.height
    m = SPACE * max(x2 - x1, y2 - y1)
    left, top = int(x1 - m), int(y1 - m)
    cut = img.crop((left, top, int(x2 + m) + 1, int(y2 + m) + 1))  # black where the picture ends
    k = LOOK / max(cut.size)
    rgb = np.asarray(cut.resize((max(1, round(cut.width * k)), max(1, round(cut.height * k))), Image.Resampling.LANCZOS))
    want = [(x1 - left) * k, (y1 - top) * k, (x2 - left) * k, (y2 - top) * k]
    for size in (LOOK, LOOK // 2):  # a face that fills the picture is easier to find in a smaller one
        faces.DET = size
        found = [f for f in faces.detect(rgb) if want[0] < (f[0][0] + f[0][2]) / 2 < want[2] and want[1] < (f[0][1] + f[0][3]) / 2 < want[3]]
        if len(found) > 1:
            break
        if found:
            box, _, points = found[0]
            if min(box[2] - box[0], box[3] - box[1]) / k < MIN_FACE or _overlap(box, want) < .15:
                break
            return np.asarray(faces.embed(rgb, points), np.float32).tobytes(), sides.number(points)
    return None, sides.NOT_FOUND


def fill(conn, cancel=None, faces=None) -> int:
    """Look at the marks nobody has looked at: the window was closed too early, or the AI was not there."""
    n = 0
    for r in conn.execute("SELECT f.id, f.x1, f.y1, f.x2, f.y2, MIN(s.path) AS path FROM face f JOIN seen s ON s.hash=f.hash "
                          "WHERE f.marked=2 AND f.side IS NULL AND f.rejected=0 GROUP BY f.id").fetchall():
        if cancel is not None and cancel.is_set():
            break
        try:
            img = picture(r["path"])
        except (OSError, ValueError):
            continue
        if faces is None:
            from .models import Faces
            faces = Faces(False, threads=2)
        keep(conn, r["id"], *look(faces, img, [r[k] for k in ("x1", "y1", "x2", "y2")]))
        n += 1
    return n
