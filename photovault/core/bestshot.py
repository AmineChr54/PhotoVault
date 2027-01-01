"""Series of near-identical photos (eight selfies in a row) and which one came out best. Only suggestions: files are
read, never changed.

Everything is measured on a grey copy of about 1000 pixels, once per file, and remembered in the table `quality`."""
import collections
import datetime as dt
import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageFilter, ImageOps, ImageStat

from . import hashing, marks, periods

GAP = 60      # seconds between one photo and the next in a series
ALIKE = 12    # differing dhash bits (of 64) to one of the last photos of the series...
DRIFT = 20    # ...and to its first one, so a slow pan doesn't become one long series
SIDE = 1000   # pixels of the longer side when measuring
VERSION = 1   # raise it when measure() changes, then everything is measured again
TABLE = "CREATE TABLE IF NOT EXISTS quality (key TEXT PRIMARY KEY, version INTEGER NOT NULL, boxes TEXT, data TEXT NOT NULL)"
# "IMG_1 (edited).jpg", "IMG_1(2).jpg", "IMG_1~3.jpg": the same photo again, not another shot of the series
_VERSION_OF = re.compile(r"( ?\((edited ?)?\d*\)|[-_ ](edited|copy|kopie|copie)|~\d+)+$", re.I)
_EDGES = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=2, offset=128)
_ALL, _CENTRE = (0, 0, 1, 1), (0.25, 0.25, 0.75, 0.75)


def _noop(*a):
    pass


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError


# ---------- measuring ----------
def _grey(path):
    with Image.open(path) as img:
        if img.mode[0] in "IF":  # 16 bit and more: turning it into 8 bit would only show white
            raise ValueError("unsupported depth")
        k = SIDE / max(img.size)
        if k < 1:
            img.draft("L", (int(img.width * k), int(img.height * k)))
        if "A" in img.getbands() or "transparency" in img.info:  # see-through parts are neither black nor white
            img = img.convert("RGBA")
            img = Image.alpha_composite(Image.new("RGBA", img.size, (128, 128, 128, 255)), img)
        img = ImageOps.exif_transpose(img).convert("L")
    img.thumbnail((SIDE, SIDE))
    if min(img.size) < 64:
        raise ValueError("too small")
    return img


def _edges(img):
    """How much each pixel differs from its neighbours, halved so that strong edges fit into 0-255, around 128."""
    e = img.filter(_EDGES)
    return e.crop((1, 1, e.width - 1, e.height - 1))


def _variance(img, box):
    x1, y1, x2, y2 = (min(1, max(0, v)) for v in box)
    px = (int(x1 * img.width), int(y1 * img.height), int(x2 * img.width), int(y2 * img.height))
    return ImageStat.Stat(img.crop(px)).var[0] if px[2] - px[0] > 3 and px[3] - px[1] > 3 else None


def _sharpness(img, edges, box):
    """Fine edges compared with the contrast there, which blur and brightness hardly change. Only the photos of one
    series can be compared like this, because it depends on what they show."""
    fine, contrast = _variance(edges, box), _variance(img, box)
    return None if fine is None or contrast is None else fine / (contrast + 10)


def _sharpest_tile(img):
    """Fine edges compared with coarse ones, in the sharpest of 16 tiles: a sharp face before a soft background is not
    a blurry photo. Unlike _sharpness this says something about a single photo: 0.12 and more if it is sharp, 0.05 and
    less if it is very blurry. None if too few tiles show anything, like fog or a wall."""
    for k in (2, 4):  # with a lot of blur only the smaller picture still has edges
        fine, coarse = _edges(img.reduce(k)), _edges(img.reduce(4 * k))
        found = []
        for box in ((x / 4, y / 4, (x + 1) / 4, (y + 1) / 4) for x in range(4) for y in range(4)):
            f, c = _variance(fine, box), _variance(coarse, box)
            if c and c >= 8:
                found.append(max(0, f - 0.4) / c)  # 0.4 is what rounding to whole grey values adds
        if len(found) >= 4:
            return max(found)
    return None


def _percentile(hist, share):
    left = share * sum(hist)
    for value, n in enumerate(hist):
        left -= n
        if left < 0:
            return value
    return 255


def measure(path, boxes=()) -> dict:
    """boxes: faces as (x1, y1, x2, y2, ...) in fractions of the upright picture, the way the AI index stores them."""
    img = _grey(path)
    hist, n = img.histogram(), img.width * img.height
    edges = _edges(img)
    found = []
    for x1, y1, x2, y2 in (b[:4] for b in boxes):
        s = _sharpness(img, edges, (x1, y1, x2, y2))
        if s is not None and min((x2 - x1) * img.width, (y2 - y1) * img.height) >= 24:
            found.append((s, (x2 - x1) * (y2 - y1)))
    area = sum(a for _, a in found)
    return {"sharp": _sharpness(img, edges, _ALL), "centre": _sharpness(img, edges, _CENTRE),
            "face": sum(s * a for s, a in found) / area if area else None,
            "tile": _sharpest_tile(img),
            "light": sum(v * c for v, c in enumerate(hist)) / n,
            "burnt": sum(hist[253:]) / n, "black": sum(hist[:3]) / n,
            "low": _percentile(hist, 0.005), "high": _percentile(hist, 0.995)}


def remembered(conn, rows, work, progress=_noop, cancel=None, faces=None, text="Looking at photos") -> dict:
    """{id: work(path, boxes)} for these files (rows with id, key, path). Only files not measured before are opened.
    Files that can't be read are left out and tried again next time."""
    conn.execute(TABLE)
    known = {r["key"]: (r["boxes"], r["data"]) for r in
             conn.execute("SELECT key, boxes, data FROM quality WHERE version=?", (VERSION,))}
    out, todo = {}, []
    for r in rows:
        boxes = [[round(float(v), 4) for v in b[:4]] for b in (faces or {}).get(r["path"], ())]
        sig, old = json.dumps(boxes), known.get(r["key"])
        if old and (old[0] == sig or not boxes):
            out[r["id"]] = json.loads(old[1])
        else:
            todo.append((r, boxes, sig))

    def job(item):
        try:
            return work(item[0]["path"], item[1])
        except Exception:  # damaged, unsupported or gone
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        for i in range(0, len(todo), 60):
            _check(cancel)
            chunk = todo[i:i + 60]
            for (r, _, sig), data in zip(chunk, list(pool.map(job, chunk))):
                if data is not None:
                    out[r["id"]] = data
                    conn.execute("INSERT OR REPLACE INTO quality(key, version, boxes, data) VALUES (?,?,?,?)",
                                 (r["key"], VERSION, sig, json.dumps(data)))
            conn.commit()
            done = i + len(chunk)
            progress(done, len(todo), f"{text} {done:,}/{len(todo):,}")
    return out


# ---------- finding series ----------
def _candidates(conn) -> list:
    """Photos with another one close in time, oldest first. A time of exactly midnight means only the day is known,
    and rough dates stand one second apart without having been taken like that."""
    rows = conn.execute(f"""SELECT id, path, name, size, hash, dhash, date_taken, COALESCE(width * height, 0) AS pixels,
                                   {marks.KEY} AS key, {marks.KEY} IN (SELECT key FROM marks WHERE favorite=1) AS favorite
                            FROM files WHERE {periods.DATED} AND NOT {marks.ROUGH} AND kind='image' AND size>0
                            AND date_taken NOT LIKE '%00:00:00' ORDER BY date_taken, id""").fetchall()
    same = {}
    for r in rows:
        stem = os.path.splitext(r["name"])[0].lower()
        base = _VERSION_OF.sub("", stem)
        rank = (not r["favorite"], base != stem, -r["pixels"], r["id"])
        k = (r["date_taken"], base)
        if k not in same or rank < same[k][0]:
            same[k] = (rank, r)
    timed = []
    for _, r in same.values():
        try:
            timed.append({**dict(r), "t": dt.datetime.fromisoformat(r["date_taken"]).timestamp()})
        except (ValueError, OSError, OverflowError):
            pass
    timed.sort(key=lambda r: (r["t"], r["name"], r["id"]))
    t = [-math.inf] + [r["t"] for r in timed] + [math.inf]
    return [r for i, r in enumerate(timed, 1) if t[i] - t[i - 1] <= GAP or t[i + 1] - t[i] <= GAP]


def _fill_dhash(conn, rows, progress, cancel) -> None:
    todo = [r for r in rows if r["dhash"] is None]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i in range(0, len(todo), 120):
            _check(cancel)
            chunk = todo[i:i + 120]
            for r, h in zip(chunk, list(pool.map(lambda r: hashing.dhash(r["path"]), chunk))):
                r["dhash"] = h or ""
                if h or os.path.isfile(r["path"]):  # a disk that is not there says nothing about the photo
                    conn.execute("UPDATE files SET dhash=? WHERE id=?", (h or "", r["id"]))
            conn.commit()
            done = i + len(chunk)
            progress(done, len(todo), f"Comparing photos {done:,}/{len(todo):,}")


def _group(rows, cancel) -> list:
    running, done = [], []
    for n, r in enumerate(rows):
        if n % 200 == 0:
            _check(cancel)
        v = int(r["dhash"] or "0", 16)
        if not 6 <= v.bit_count() <= 58:  # nearly blank, looks like every other blank one (as in dupes)
            continue
        r["bits"] = v
        done += [s for s in running if r["t"] - s[-1]["t"] > GAP]
        running = [s for s in running if r["t"] - s[-1]["t"] <= GAP]  # several, two phones may take turns
        near = [(min((v ^ m["bits"]).bit_count() for m in s[-4:]), i) for i, s in enumerate(running)
                if (v ^ s[0]["bits"]).bit_count() <= DRIFT]
        if near and min(near)[0] <= ALIKE:
            running[min(near)[1]].append(r)
        else:
            running.append([r])
    return [s for s in done + running if len(s) > 1]


def _without_copies(conn, series, cancel) -> list:
    """One photo per content. Only files of the same size are compared."""
    sizes = collections.Counter(r["size"] for r in series)
    out = {}
    for r in series:
        h = r["hash"]
        if not h and sizes[r["size"]] > 1:
            _check(cancel)
            try:
                h = hashing.full_hash(r["path"], cancel)
            except OSError:
                continue
            conn.execute("UPDATE files SET hash=? WHERE id=?", (h, r["id"]))
            conn.commit()
        k = h or r["id"]
        if k not in out or (r["favorite"] and not out[k]["favorite"]):
            out[k] = r
    return sorted(out.values(), key=lambda r: (r["t"], r["name"], r["id"]))


# ---------- choosing ----------
def _judge(series, data) -> dict:
    d = {r["id"]: data[r["id"]] for r in series}
    ids = list(d)
    faces = all(m.get("face") is not None for m in d.values())
    focus = {i: m["face"] if faces else 0.6 * m["centre"] + 0.4 * m["sharp"] for i, m in d.items()}
    sharpest = max(focus.values()) or 1
    pixels = {r["id"]: r["pixels"] for r in series}
    small = {i for i in ids if 0 < pixels[i] < 0.6 * max(pixels.values())}
    burnt, black = (min(m[k] for m in d.values()) for k in ("burnt", "black"))

    def score(i):
        m = d[i]
        light = min(1, max(0, 80 - m["light"], m["light"] - 180) / 80)
        clipped = min(0.3, 2 * (m["burnt"] - burnt)) + min(0.15, m["black"] - black)
        return math.sqrt(focus[i] / sharpest) - 0.3 * light - clipped - 0.3 * (i in small)

    fav = {r["id"] for r in series if r["favorite"]}
    best = max(ids, key=lambda i: (i in fav, round(score(i) * 25), pixels[i], -ids.index(i)))

    what, reasons = "faces" if faces else "picture", {}
    for i in ids:
        if i == best:
            continue
        m, b, why = d[i], d[best], []
        if focus[i] < 0.6 * focus[best]:
            why.append(f"{what} less sharp")
        elif focus[i] > focus[best] / 0.6:
            why.append(f"{what} sharper")
        if m["light"] < b["light"] - 20:
            why.append("darker")
        elif m["light"] > b["light"] + 20:
            why.append("brighter")
        if m["burnt"] > b["burnt"] + 0.03:
            why.append("more pure white areas")
        if m["black"] > b["black"] + 0.05:
            why.append("more pure black areas")
        if i in small and best not in small:
            why.append("fewer pixels")
        reasons[i] = "Compared with the suggested one: " + ", ".join(why) if why else "About as good as the suggested one"
    others = [focus[i] for i in ids if i != best]
    if best in fav:
        reasons[best] = "You marked it as a favourite"
    elif focus[best] > max(others) / 0.8:
        reasons[best] = f"Sharpest {what} of {len(ids)}"
    elif all(r.startswith("About") for r in reasons.values()):
        reasons[best] = f"All {len(ids)} are about equally good"
    else:
        reasons[best] = f"Best mix of sharpness, light and size of {len(ids)}"
    return {"ids": ids, "best": best, "reasons": reasons}


def _kept_table(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS kept_series (key TEXT PRIMARY KEY)")


def keep(conn, ids) -> None:
    """Keep all of a series: it is not suggested again unless another photo joins it."""
    _kept_table(conn)
    for i in ids:
        r = conn.execute(f"SELECT {marks.KEY} AS k FROM files WHERE id=?", (int(i),)).fetchone()
        if not r:
            raise LookupError("A photo of this series is not there any more")
        conn.execute("INSERT OR IGNORE INTO kept_series VALUES (?)", (r["k"],))
    conn.commit()


def find(conn, progress=_noop, cancel=None, faces=None) -> list:
    """Series, newest first: {"ids": oldest first, "best": id, "reasons": {id: text}}.
    faces: {path: [(x1, y1, x2, y2, score), ...]} in fractions of the upright picture; sharpness then counts there."""
    _check(cancel)
    rows = _candidates(conn)
    _fill_dhash(conn, rows, progress, cancel)
    _kept_table(conn)
    kept = {r[0] for r in conn.execute("SELECT key FROM kept_series")}
    series = [s for s in (_without_copies(conn, s, cancel) for s in _group(rows, cancel))
              if len(s) > 1 and not all(r["key"] in kept for r in s)]
    data = remembered(conn, [r for s in series for r in s], measure, progress, cancel, faces)
    series = [[r for r in s if r["id"] in data] for s in series]
    for s in series:
        for r in s:
            if not (faces or {}).get(r["path"]):  # may be remembered from a run with faces
                data[r["id"]]["face"] = None
    series = sorted((s for s in series if len(s) > 1), key=lambda s: (s[-1]["t"], s[-1]["id"]), reverse=True)
    return [_judge(s, data) for s in series]
